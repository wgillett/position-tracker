import contextlib
import re
from datetime import date
from urllib.parse import urlsplit

import click
from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import Frame, Locator, Page
from playwright.sync_api import TimeoutError as PlaywrightTimeoutError

from position_tracker.models import Position, mask_account_number
from position_tracker.scrapers.base import FirmScraper, LoginRequired
from position_tracker.scrapers.vanguard_dom import (
    connect_holdings,
    describe_accordion,
    describe_accounts,
    describe_holdings,
)

_HOLDINGS_CHECK_MS = 15_000
# Vanguard's authentication flow runs on a separate "logon" subdomain (unlike
# Fidelity, which redirects to a /login path on the same host) -- match both
# so a future change to either flow doesn't silently break detection.
_LOGIN_URL_PATTERN = re.compile(r"logon|login|signin", re.IGNORECASE)

# Splits an account accordion's heading, e.g.
# "Walter Gillett — Traditional IRA Brokerage Account — 12345678*", on the em
# dash Vanguard uses as a separator.
_HEADING_SEPARATOR = re.compile(r"\s+[—–-]\s+")

# The settlement (sweep) fund's card has no symbol in its markup, so known
# fund names are mapped to their symbol by hand. Add an entry here (and see
# the ValueError raised below) if a new settlement fund name is encountered.
_SETTLEMENT_FUND_SYMBOLS = {
    "VANGUARD FEDERAL MONEY MARKET FUND": "VMFXX",
}

# Extracts the Vanguard account id embedded in a settlement-fund card's
# details link, e.g. "/en/.../holding-details/123456789012345?positionId=...",
# so each settlement-fund balance can be matched to its account without
# assuming it's nested inside that account's DOM container.
_ACCOUNT_ID_IN_HREF = re.compile(r"/holding-details/(\d+)")

# The "(Settlement fund)" label Vanguard shows beside the fund name in each
# account's balance card. Counting these independently of the card selectors
# lets us notice cards the selectors fail to match, instead of silently
# dropping the balance.
_SETTLEMENT_FUND_LABEL = re.compile(r"\(\s*settlement fund\s*\)", re.IGNORECASE)


class VanguardScraper(FirmScraper):
    def _holdings_visible(self, page: Page) -> Locator:
        return (
            page.locator(self._selector("expand_accounts_button"))
            .or_(page.locator(self._selector("account_container")))
            .or_(page.get_by_role("heading", name=re.compile(r"^Holdings\b", re.I)))
            .filter(visible=True)
            .first
        )

    def _on_holdings_url(self, page: Page) -> bool:
        current = urlsplit(page.url)
        target = urlsplit(self._positions_url())
        return (
            current.scheme == target.scheme
            and current.netloc == target.netloc
            and current.path.rstrip("/") == target.path.rstrip("/")
        )

    def is_logged_in(self, page: Page) -> bool:
        """Allow time for redirects without making login depend on the accordion UI."""
        click.echo("Checking cached Vanguard login. Keep the browser open during this check.")
        page.goto(self._positions_url())
        if _LOGIN_URL_PATTERN.search(page.url):
            return False
        logoff = page.get_by_text(re.compile(r"^log\s*off$", re.I)).filter(visible=True)
        password = page.locator("input[type=password]:visible")
        markers = self._holdings_visible(page).or_(logoff).or_(password).first
        # The normal locators cannot see Holdings until we connect its closed root.
        initial_wait = min(2_000, _HOLDINGS_CHECK_MS)
        try:
            markers.wait_for(state="visible", timeout=initial_wait)
        except PlaywrightTimeoutError:
            if _LOGIN_URL_PATTERN.search(page.url):
                return False
            if self._on_holdings_url(page):
                self._holdings_frame(page)
            remaining = _HOLDINGS_CHECK_MS - initial_wait
            if remaining > 0:
                with contextlib.suppress(PlaywrightTimeoutError):
                    markers.wait_for(state="visible", timeout=remaining)
        if _LOGIN_URL_PATTERN.search(page.url) or password.count():
            return False
        self._check_page(page)
        return (
            self._holdings_visible(page).is_visible()
            or bool(logoff.count())
            or self._on_holdings_url(page)
        )

    @staticmethod
    def _check_page(page: Page) -> None:
        if page.locator("input[type=password]:visible").count() or _LOGIN_URL_PATTERN.search(
            page.url
        ):
            raise LoginRequired(
                "Vanguard returned to login. Log in and open Holdings before pressing Enter."
            )
        if page.get_by_text(re.compile(r"something went wrong", re.I)).first.is_visible():
            raise ValueError("Vanguard reported 'Something went wrong'. Try again later.")

    def wait_for_manual_login(self, page: Page) -> None:
        """Keep the current page when session verification already opened Vanguard."""
        if page.url == "about:blank":
            page.goto(self.config.login_url)
        while True:
            input(
                "\nComplete login and MFA if needed, open Holdings, "
                "then press Enter here to continue... "
            )
            try:
                self._check_page(page)
            except LoginRequired:
                click.echo("Vanguard is still showing login. The browser will stay open.")
                continue
            return

    @staticmethod
    def _click_reason(error: PlaywrightTimeoutError) -> str:
        # Playwright call logs can include account markup. Only report fixed labels.
        log = str(error)
        for marker, reason in (
            ("intercepts pointer events", "another element intercepted the click"),
            ("element is not enabled", "button disabled"),
            ("element is not stable", "button moving"),
            ("element is not visible", "button hidden"),
            ("element was detached", "button removed during click"),
        ):
            if marker in log:
                return reason
        return "click timed out"

    def _expand_failure(self, page: Page, error: PlaywrightTimeoutError) -> str:
        button = page.locator(self._selector("expand_accounts_button"))
        if button.count():
            return f"Could not click 'Expand all': {self._click_reason(error)}."
        controls = self._selector("account_controls")
        if page.locator(controls).count():
            return (
                "Found account controls but no 'Expand all' button. Check its label and selector."
            )
        return "No 'Expand all' button or account controls found. Check the Holdings page layout."

    def _holdings_frame(self, page: Page) -> Frame:
        controls = self._selector("account_controls")
        for frame in page.frames:
            if frame.locator(controls).count():
                return frame
        try:
            if connect_holdings(page, controls):
                click.echo("Found Vanguard Holdings in a closed shadow root.")
        except PlaywrightError:
            raise ValueError("Could not inspect the Vanguard Holdings component.") from None
        return page.main_frame

    def _expand_accounts(self, page: Page) -> Frame:
        def expand(timeout: int) -> Frame:
            # A walkthrough can delay rendering or replace the Holdings component.
            holdings = self._holdings_frame(page)
            button = holdings.locator(self._selector("expand_accounts_button"))
            try:
                button.click(timeout=timeout)
            except PlaywrightTimeoutError:
                if button.count() or got_it.count():
                    raise
                # A late closed root or iframe needs fresh discovery.
                holdings = self._holdings_frame(page)
                button = holdings.locator(self._selector("expand_accounts_button"))
                if not button.count():
                    raise
                button.click(timeout=timeout)
            return holdings

        got_it = page.locator(self._selector("walkthrough_got_it"))
        # A locator handler can trigger itself when it clicks the same button.
        # Keep both actions in one loop, including tips that arrive mid-click.
        dismissed = 0
        while True:
            if not got_it.count():
                try:
                    return expand(_HOLDINGS_CHECK_MS)
                except PlaywrightTimeoutError as exc:
                    self._check_page(page)
                    if not got_it.count():
                        raise ValueError(self._expand_failure(page, exc)) from exc

            if dismissed == 10:
                raise ValueError("Vanguard walkthrough still visible after 10 'Got it' clicks.")
            # Visible tips may overlap. Try the newest first, letting Playwright
            # check which button can actually receive a click.
            count = got_it.count()
            for index in reversed(range(count)):
                try:
                    got_it.nth(index).click(timeout=1_500)
                    break
                except PlaywrightTimeoutError as exc:
                    self._check_page(page)
                    click.echo(f"Walkthrough 'Got it': {self._click_reason(exc)}.")
            else:
                # A fading or inactive tip can still match :visible. Try a
                # normal click on Holdings before asking for manual intervention.
                try:
                    return expand(2_000)
                except PlaywrightTimeoutError:
                    self._check_page(page)
                input(
                    "\nCannot click 'Got it' or 'Expand all'. Dismiss any walkthroughs "
                    "in the browser, stay on Holdings, then press Enter to retry... "
                )
                self._check_page(page)
                self.session_needs_update = True
                try:
                    return expand(_HOLDINGS_CHECK_MS)
                except PlaywrightTimeoutError as exc:
                    self._check_page(page)
                    raise ValueError(self._expand_failure(page, exc)) from exc
            self.session_needs_update = True
            dismissed += 1
            click.echo("Clicked 'Got it' on a Vanguard walkthrough tip.")
            with contextlib.suppress(PlaywrightTimeoutError):
                got_it.first.wait_for(state="visible", timeout=600)

    def scrape_positions(self, page: Page) -> list[Position]:
        """Each account is its own accordion,
        expanded by clicking "Expand all" once up front. Each account's
        holdings live in their own <table>, with category-header rows (e.g.
        "Mutual funds") interspersed among the real holding rows -- see
        config/vanguard.yaml for why column position is resolved dynamically
        instead of hardcoded. The settlement/sweep fund balance renders in a
        separate card rather than this table; it's matched to its account via
        the account id embedded in the card's own link, not DOM nesting (that
        hasn't been confirmed live)."""
        self._check_page(page)
        # Reuse Holdings after session verification or manual navigation.
        if not self._on_holdings_url(page) and not self._holdings_visible(page).is_visible():
            page.goto(self._positions_url())
            self.jittered_delay()
        self._check_page(page)
        click.echo("Checking Vanguard walkthroughs and expanding Holdings…")
        holdings = self._expand_accounts(page)
        self.jittered_delay()

        self._check_page(page)
        click.echo("Reading expanded Vanguard accounts…")
        # Expanding the accordions can replace the host of the closed root.
        # The old host's Playwright connection does not follow its replacement.
        controls = self._selector("account_controls")
        if holdings.is_detached() or not holdings.locator(controls).count():
            holdings = self._holdings_frame(page)
        accounts = holdings.locator(self._selector("account_container"))
        try:
            accounts.first.wait_for(state="attached", timeout=3_000)
        except PlaywrightTimeoutError:
            self._check_page(page)
            holdings = self._holdings_frame(page)
            accounts = holdings.locator(self._selector("account_container"))
            if not accounts.count():
                raise ValueError(
                    "No account containers found after expanding Vanguard Holdings. "
                    f"Controls present: {bool(holdings.locator(controls).count())}. "
                    f"Layout: {describe_holdings(holdings)}. "
                    f"Table layout (inner to outer): {describe_accounts(holdings)}"
                ) from None
        account_count = accounts.count()

        today = date.today()
        positions: list[Position] = []
        account_info: dict[str, tuple[str, str]] = {}
        seen_account_ids: set[str] = set()

        for i in range(account_count):
            account = accounts.nth(i)
            account_id = (
                account.get_attribute("account-id")
                or account.get_attribute("data-account-id")
                or (account.get_attribute("data-testid") or "").removeprefix("account-id:")
            )
            if not account_id or account_id in seen_account_ids:
                raise ValueError("Missing or duplicate Vanguard account identifier.")
            seen_account_ids.add(account_id)

            # The full name may be in an open shadow root outside the slotted
            # heading. Its text includes the number even when the label omits it.
            full_name = account.locator(self._selector("account_full_name"))
            full_name_count = full_name.count()
            short_label = False
            if full_name_count:
                if full_name_count != 1:
                    raise ValueError("Expected one full Vanguard account name.")
                text = full_name.text_content() or ""
            else:
                heading = account.locator(self._selector("account_heading"))
                if heading.count() != 1:
                    raise ValueError(
                        f"Expected one Vanguard account heading. {describe_accordion(account)}"
                    )
                label = heading.locator(self._selector("account_label"))
                label_count = label.count()
                if label_count > 1:
                    raise ValueError("Expected one Vanguard account label.")
                short_label = label_count == 1
                text = (label.text_content() or "") if short_label else heading.inner_text()
            try:
                parsed_heading = self._parse_heading(text)
            except ValueError as exc:
                raise ValueError(f"{exc} {describe_accordion(account)}") from None
            tables = account.locator(self._selector("holdings_table"))
            if parsed_heading is None:
                if tables.count() and not short_label:
                    raise ValueError(
                        f"Account tables lack a recognized number. {describe_accordion(account)}"
                    )
                # Numberless views can contain summary and holdings tables too.
                label_text = " ".join(text.split())
                if any(char.isdigit() for char in label_text):
                    click.echo("Skipping Vanguard account view with an unrecognized number.")
                else:
                    click.echo(f"Skipping Vanguard account view without a number: {label_text}")
                continue
            account_name, account_number = parsed_heading
            account_info[account_id] = (account_name, account_number)

            if tables.count() == 0:
                # An account with no tradeable holdings (e.g. cash-only) has no
                # holdings table at all -- nothing to scrape for it.
                continue
            candidates = []
            for table in tables.all():
                columns = self._holding_columns(table)
                if columns:
                    candidates.append((table, columns))
            if len(candidates) != 1:
                raise ValueError(
                    "Could not identify a unique Quantity and Current balance table. "
                    + describe_accordion(account)
                )
            table, columns = candidates[0]
            quantity_index = columns["quantity"]
            balance_index = columns["balance"]

            rows = table.locator(self._selector("holding_row"))
            if not rows.count() and table.locator("tbody td").count():
                raise ValueError(f"Unrecognized holding rows. {describe_accordion(account)}")
            for r in range(rows.count()):
                row = rows.nth(r)
                symbol_locator = row.locator(self._selector("symbol"))
                description_locator = row.locator(self._selector("description"))
                if not symbol_locator.count() and "symbol" in columns:
                    symbol_cell = row.locator(f":scope > :nth-child({columns['symbol']})")
                    link = symbol_cell.locator(self._selector("holding_link"))
                    symbol_locator = link if link.count() else symbol_cell
                if not description_locator.count() and "name" in columns:
                    name_cell = row.locator(f":scope > :nth-child({columns['name']})")
                    # Only read the name span, excluding the adjacent settlement badge.
                    name = name_cell.locator(self._selector("holding_name"))
                    description_locator = name if name.count() else name_cell
                if symbol_locator.count() != 1 or description_locator.count() != 1:
                    raise ValueError(f"Unrecognized ticker or name. {describe_accordion(account)}")
                symbol = symbol_locator.inner_text().strip()
                description = description_locator.inner_text().strip()
                if not symbol or not description:
                    raise ValueError(f"Missing ticker or name. {describe_accordion(account)}")

                quantity_cell = row.locator(f":scope > :nth-child({quantity_index})")
                balance_cell = row.locator(f":scope > :nth-child({balance_index})")

                positions.append(
                    Position(
                        firm=self.config.firm,
                        account_name=account_name,
                        account_number=account_number,
                        asset_name=description,
                        symbol=symbol,
                        shares=_parse_number(quantity_cell.inner_text()),
                        value=_parse_number(balance_cell.inner_text()),
                        date=today,
                    )
                )

        positions.extend(
            self._scrape_settlement_funds(holdings, account_info, seen_account_ids, today)
        )

        return positions

    def _scrape_settlement_funds(
        self,
        page: Frame,
        account_info: dict[str, tuple[str, str]],
        seen_account_ids: set[str],
        today: date,
    ) -> list[Position]:
        sections = page.locator(self._selector("settlement_fund_section"))

        label_count = page.get_by_text(_SETTLEMENT_FUND_LABEL).count()
        if label_count > sections.count():
            raise ValueError(
                f"Found {label_count} '(Settlement fund)' label(s) on the Vanguard "
                f"Holdings page but only {sections.count()} card(s) matching the "
                f"'settlement_fund_section' selector; at least one settlement fund "
                f"balance would be silently dropped. The page structure may have "
                f"changed. Check the settlement_fund_* selectors in "
                f"config/vanguard.yaml."
            )

        positions: list[Position] = []

        for i in range(sections.count()):
            section = sections.nth(i)
            name_link = section.locator(self._selector("settlement_fund_name")).first
            href = name_link.get_attribute("href") or ""
            match = _ACCOUNT_ID_IN_HREF.search(href)
            if match is None:
                raise ValueError(
                    "Could not find an account id in settlement fund link; "
                    "the page structure may have changed. Check the "
                    "'settlement_fund_name' selector in config/vanguard.yaml."
                )
            account_id = match.group(1)
            if account_id not in account_info:
                if account_id in seen_account_ids:
                    # Belongs to an account we intentionally skipped (its
                    # heading had no account number) -- skip its settlement
                    # fund too, rather than treating it as a structural bug.
                    continue
                raise ValueError(
                    "Settlement fund link referenced an account id which "
                    "doesn't match any scraped account. Check the selectors in "
                    "config/vanguard.yaml."
                )
            account_name, account_number = account_info[account_id]

            fund_name = name_link.inner_text().strip()
            symbol = _SETTLEMENT_FUND_SYMBOLS.get(fund_name.upper())
            if symbol is None:
                raise ValueError(
                    f"Unknown settlement fund {fund_name!r}; add its symbol to "
                    f"_SETTLEMENT_FUND_SYMBOLS in src/position_tracker/scrapers/vanguard.py."
                )

            balance_locator = section.locator(self._selector("settlement_fund_balance"))
            value = _parse_number(balance_locator.inner_text())

            positions.append(
                Position(
                    firm=self.config.firm,
                    account_name=account_name,
                    account_number=account_number,
                    asset_name=fund_name,
                    symbol=symbol,
                    # The settlement fund's NAV is fixed at $1, so shares == dollars;
                    # no share count is ever shown in this card's markup.
                    shares=value,
                    value=value,
                    date=today,
                )
            )

        return positions

    def _holding_columns(self, table: Locator) -> dict[str, int]:
        """Read light-DOM labels inside sort controls, ignoring hidden grouping rows."""
        columns: dict[str, int] = table.evaluate(
            r"""
            (table, selector) => {
                const labels = new Map([
                    ["symbol", "symbol"], ["name", "name"], ["quantity", "quantity"],
                    ["shares", "quantity"], ["current balance", "balance"]
                ]);
                const columns = {};
                let row;
                for (const cell of table.querySelectorAll(selector)) {
                    if (cell.closest("table") !== table) continue;
                    const label = cell.textContent.trim().toLowerCase().replace(/\s+/g, " ");
                    const key = labels.get(label);
                    if (!key) continue;
                    if (columns[key] || (row && cell.parentElement !== row)) return {};
                    row = cell.parentElement;
                    columns[key] = cell.cellIndex + 1;
                }
                return columns.quantity && columns.balance ? columns : {};
            }
            """,
            self._selector("column_headers"),
        )
        return columns

    def _parse_heading(self, text: str) -> tuple[str, str] | None:
        """Split an account accordion heading like
        "Walter Gillett — Traditional IRA Brokerage Account — 12345678*" into
        (account_name, masked_account_number). account_name keeps everything
        before the number ("Walter Gillett — Traditional IRA Brokerage
        Account"), since the account holder's name distinguishes accounts of
        the same type held by different family members. Vanguard's own
        trailing '*' is discarded in favor of masking the digits ourselves.

        Returns None for a heading with no trailing number segment (just
        "Name — Account Type"), observed for defunct/duplicate account
        entries with no real holdings -- callers should skip these rather
        than treat them as an error."""
        parts = _HEADING_SEPARATOR.split(" ".join(text.split()))
        if len(parts) == 2 and not re.fullmatch(r"[. …•*]*\d{4,}\*?", parts[-1]):
            return None
        if len(parts) < 2:
            raise ValueError(
                "Could not parse account name/number from heading; "
                "expected 'Name — Account Type — Number*' (or 'Name — Account "
                "Type' for a numberless account). Check the 'account_heading' "
                "selector in config/vanguard.yaml."
            )
        account_name = " — ".join(part.strip() for part in parts[:-1])
        number = re.fullmatch(r"[. …•*]*(\d{4,})\*?", parts[-1])
        if not number:
            raise ValueError("Could not find an account number in heading")
        return account_name, mask_account_number(number.group(1))

    def _positions_url(self) -> str:
        if not self.config.positions_url:
            raise ValueError("config/vanguard.yaml is missing 'positions_url'")
        return self.config.positions_url

    def _selector(self, key: str) -> str:
        try:
            return self.config.selectors[key]
        except KeyError as exc:
            raise ValueError(
                f"config/vanguard.yaml is missing selector '{key}' under 'selectors:'"
            ) from exc


def _parse_number(text: str) -> float:
    cleaned = re.sub(r"[^0-9.\-]", "", text)
    if not cleaned:
        raise ValueError(f"Could not parse numeric value from {text!r}")
    return float(cleaned)
