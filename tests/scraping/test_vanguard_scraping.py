from pathlib import Path

import keyring
import pytest
from playwright.sync_api import Page, Route

from position_tracker.firm_config import FirmConfig, load_firm_config
from position_tracker.scrapers.vanguard import VanguardScraper
from position_tracker.settings import Settings

_POSITIONS_URL = "https://vanguard.example/investments/"

_CONTROLS = """
<secure-site-v1-account-group-actions class="account-accordion-controls">
  <c11n-web-v1-link><button type="button">Collapse all</button></c11n-web-v1-link>
  <c11n-web-v1-link>
    <button type="button" onclick="document.querySelector('#accounts')?.replaceWith(
        document.querySelector('#accounts').content)">
      <span class="account-accordion-controls--icon"></span>Expand all
    </button>
  </c11n-web-v1-link>
</secure-site-v1-account-group-actions>
"""

# Approximates Vanguard's real Holdings page markup: each account is its own
# accordion (data-testid="account-id:<id>") with its own <table>. The header
# row's column order deliberately doesn't put quantity/balance in the same
# position, to prove VanguardScraper resolves column position dynamically
# (from the header) rather than assuming a fixed index. Category-header rows
# (e.g. "Mutual funds") share the <tr> shape of real holding rows but use
# scope="colgroup" on their lone cell instead of scope="row".
_FIXTURE_HTML = (
    _CONTROLS
    + """
<template id="accounts">

<div data-testid="account-id:111111111111111">
  <span class="c11n-accordion__heading">
    Test Person — Traditional IRA Brokerage Account — 12345678*
  </span>
  <table>
    <thead>
      <tr>
        <th data-testid="symbol-column">Symbol</th>
        <th data-testid="price-column">Price</th>
        <th data-testid="quantity-column">Quantity</th>
        <th>Unrealized gain/loss</th>
        <th data-testid="current-balance-column">Current balance</th>
      </tr>
    </thead>
    <tbody>
      <tr><th scope="colgroup" colspan="5">Mutual funds</th></tr>
      <tr>
        <th scope="row">
          <span class="holding-ticker">VFIAX</span>
          <span class="holding-name__text">VANGUARD 500 INDEX ADMIRAL CL</span>
        </th>
        <td>$450.00</td>
        <td>10.123</td>
        <td>$50.00</td>
        <td>$4,555.35</td>
      </tr>
    </tbody>
  </table>
</div>

<app-settlement-fund>
  <a data-testid="settlementFundName"
     href="/en/investor/portfolio/investments/holding-details/111111111111111?positionId=1">
    Vanguard Federal Money Market Fund
  </a>
  <span>(Settlement fund)</span>
  <p data-testid="settlement-fund-balance">$0.86</p>
</app-settlement-fund>

<div data-testid="account-id:222222222222222">
  <span class="c11n-accordion__heading">
    Test Person — Rollover IRA Brokerage Account — 87654321*
  </span>
  <table>
    <thead>
      <tr>
        <th data-testid="symbol-column">Symbol</th>
        <th data-testid="price-column">Price</th>
        <th data-testid="quantity-column">Quantity</th>
        <th>Unrealized gain/loss</th>
        <th data-testid="current-balance-column">Current balance</th>
      </tr>
    </thead>
    <tbody>
      <tr><th scope="colgroup" colspan="5">Stocks</th></tr>
      <tr>
        <th scope="row">
          <span class="holding-ticker">AAPL</span>
          <span class="holding-name__text">APPLE INC</span>
        </th>
        <td>$180.00</td>
        <td>5</td>
        <td>$0.00</td>
        <td>$900.00</td>
      </tr>
    </tbody>
  </table>
</div>

<div data-testid="account-id:333333333333333">
  <span class="c11n-accordion__heading">
    Test Person — Cash Management Account — 55555555*
  </span>
</div>

<div data-testid="account-id:444444444444444">
  <span class="c11n-accordion__heading">
    Test Person — SEP-IRA
  </span>
</div>

<app-settlement-fund>
  <a data-testid="settlementFundName"
     href="/en/investor/portfolio/investments/holding-details/444444444444444?positionId=2">
    Vanguard Federal Money Market Fund
  </a>
  <p data-testid="settlement-fund-balance">$0.00</p>
</app-settlement-fund>
</template>
"""
)


def _fulfill_positions_page(route: Route) -> None:
    route.fulfill(body=_FIXTURE_HTML, content_type="text/html; charset=utf-8")


def _config() -> FirmConfig:
    config = load_firm_config("vanguard", Path(__file__).resolve().parents[2] / "config")
    return config.model_copy(
        update={"login_url": "https://vanguard.example/login", "positions_url": _POSITIONS_URL}
    )


def _settings() -> Settings:
    return Settings(output_dir=Path("/tmp/out"), min_delay_seconds=0, max_delay_seconds=0)


def test_scrape_positions_parses_accounts_and_holdings(page: Page) -> None:
    page.route(_POSITIONS_URL, _fulfill_positions_page)

    scraper = VanguardScraper(_config(), _settings())
    positions = scraper.scrape_positions(page)

    # The third account (Cash Management) has no holdings table, and the
    # fourth (numberless "SEP-IRA") is a defunct/duplicate entry -- both must
    # be skipped entirely, along with the settlement fund card that
    # references the numberless account, rather than raising or producing a
    # bogus position.
    assert len(positions) == 3

    ira_holding = positions[0]
    assert ira_holding.firm == "vanguard"
    assert ira_holding.account_name == "Test Person — Traditional IRA Brokerage Account"
    assert ira_holding.account_number == "...5678"
    assert ira_holding.symbol == "VFIAX"
    assert ira_holding.asset_name == "VANGUARD 500 INDEX ADMIRAL CL"
    assert ira_holding.shares == 10.123
    assert ira_holding.value == 4555.35

    rollover_holding = positions[1]
    assert rollover_holding.account_name == "Test Person — Rollover IRA Brokerage Account"
    assert rollover_holding.account_number == "...4321"
    assert rollover_holding.symbol == "AAPL"
    assert rollover_holding.shares == 5.0
    assert rollover_holding.value == 900.0

    # The settlement fund card is matched to its account (Traditional IRA) via
    # the account id embedded in its link, not DOM nesting.
    settlement_fund = positions[2]
    assert settlement_fund.account_name == "Test Person — Traditional IRA Brokerage Account"
    assert settlement_fund.account_number == "...5678"
    assert settlement_fund.symbol == "VMFXX"
    assert settlement_fund.asset_name == "Vanguard Federal Money Market Fund"
    assert settlement_fund.shares == 0.86
    assert settlement_fund.value == 0.86


def _fulfill_unknown_settlement_fund_page(route: Route) -> None:
    html = (
        _CONTROLS
        + """
    <div data-testid="account-id:111111111111111">
      <span class="c11n-accordion__heading">
        Test Person — Traditional IRA Brokerage Account — 12345678*
      </span>
    </div>
    <app-settlement-fund>
      <a data-testid="settlementFundName"
         href="/en/investor/portfolio/investments/holding-details/111111111111111?positionId=1">
        Some New Settlement Fund
      </a>
      <p data-testid="settlement-fund-balance">$1.00</p>
    </app-settlement-fund>
    """
    )
    route.fulfill(body=html, content_type="text/html; charset=utf-8")


def test_scrape_positions_raises_on_unknown_settlement_fund(page: Page) -> None:
    page.route(_POSITIONS_URL, _fulfill_unknown_settlement_fund_page)

    scraper = VanguardScraper(_config(), _settings())

    with pytest.raises(ValueError, match="Unknown settlement fund"):
        scraper.scrape_positions(page)


def _fulfill_unmatched_settlement_card_page(route: Route) -> None:
    # A settlement fund card whose markup lacks the expected test IDs, as
    # might happen for one account type: the label is visible, but the
    # selector matches nothing.
    html = (
        _CONTROLS
        + """
    <div data-testid="account-id:111111111111111">
      <span class="c11n-accordion__heading">
        Test Person — Traditional IRA Brokerage Account — 12345678*
      </span>
      <div class="balance-card">
        <a>Vanguard Federal Money Market Fund</a> <span>(Settlement fund)</span>
        <p>$2.06</p>
      </div>
    </div>
    """
    )
    route.fulfill(body=html, content_type="text/html; charset=utf-8")


def test_scrape_positions_raises_on_unmatched_settlement_card(page: Page) -> None:
    page.route(_POSITIONS_URL, _fulfill_unmatched_settlement_card_page)

    scraper = VanguardScraper(_config(), _settings())

    with pytest.raises(ValueError, match="Settlement fund"):
        scraper.scrape_positions(page)


def _fulfill_empty_page(route: Route) -> None:
    route.fulfill(body=_CONTROLS, content_type="text/html")


def test_scrape_positions_raises_when_no_accounts_found(page: Page) -> None:
    page.route(_POSITIONS_URL, _fulfill_empty_page)

    scraper = VanguardScraper(_config(), _settings())

    with pytest.raises(ValueError, match="No account containers found"):
        scraper.scrape_positions(page)


def test_walkthrough_dismisses_only_vanguard_tips_before_expanding(page: Page) -> None:
    html = (
        """
    <div role="dialog">
      <button class="driver-popover-next-btn" onclick="this.remove()">Got it</button>
    </div>
    <div class="vanguard-walkthrough-popover" role="dialog"
         style="position:fixed;inset:0;z-index:10;background:blue">
      <button onclick="this.remove()">Remind me later</button>
      <button class="driver-popover-next-btn" onclick="
          if (!this.dataset.next) {
            this.dataset.next = 'yes';
            this.hidden = true;
            setTimeout(() => this.hidden = false, 150);
          } else {
            this.parentElement.style.display = 'none';
          }
      ">Got it</button>
    </div>
    """
        + _FIXTURE_HTML
    )
    page.route(
        _POSITIONS_URL,
        lambda route: route.fulfill(body=html, content_type="text/html; charset=utf-8"),
    )

    positions = VanguardScraper(_config(), _settings()).scrape_positions(page)

    assert len(positions) == 3
    assert page.locator(".vanguard-walkthrough-popover").is_hidden()
    assert page.get_by_text("Remind me later").count() == 1
    assert page.get_by_role("button", name="Got it").count() == 1


def test_verified_holdings_is_not_reloaded(page: Page) -> None:
    page.route(_POSITIONS_URL, _fulfill_positions_page)
    scraper = VanguardScraper(_config(), _settings())
    assert scraper.is_logged_in(page)
    page.evaluate("window.originalPage = true")
    assert len(scraper.scrape_positions(page)) == 3
    assert page.evaluate("window.originalPage") is True


def test_cached_session_redirect_to_login(page: Page, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("position_tracker.scrapers.vanguard._HOLDINGS_CHECK_MS", 500)
    page.route(
        _POSITIONS_URL,
        lambda route: route.fulfill(
            content_type="text/html",
            body="<script>history.replaceState(null, '', '/login')</script>",
        ),
    )
    scraper = VanguardScraper(_config(), _settings())
    assert not scraper.is_logged_in(page)
    with pytest.raises(ValueError, match="returned to login"):
        scraper.scrape_positions(page)


def test_holdings_error_page(page: Page) -> None:
    page.route(
        _POSITIONS_URL,
        lambda route: route.fulfill(content_type="text/html", body="<h1>Something went wrong</h1>"),
    )
    with pytest.raises(ValueError, match="Something went wrong"):
        VanguardScraper(_config(), _settings()).scrape_positions(page)


def test_stuck_walkthrough_stops_after_ten_clicks(page: Page) -> None:
    page.set_content(
        _CONTROLS
        + """
        <div class="vanguard-walkthrough-popover" role="dialog">
          <button class="driver-popover-next-btn"
                  onclick="window.clicks = (window.clicks || 0) + 1">Got it</button>
        </div>
        """
    )
    with pytest.raises(ValueError, match="still visible after 10"):
        VanguardScraper(_config(), _settings()).scrape_positions(page)
    assert page.evaluate("window.clicks") == 10


@pytest.mark.parametrize("first_layer", [1, 3])
def test_overlapping_walkthroughs(page: Page, first_layer: int) -> None:
    tips = "".join(
        f"""
        <div class="vanguard-walkthrough-popover" role="dialog"
             style="position:fixed;inset:0;z-index:{layer};background:blue">
          <button class="driver-popover-next-btn" onclick="this.parentElement.remove()">
            Got it
          </button>
        </div>
        """
        for layer in (first_layer, 2)
    )
    page.set_content(tips + _FIXTURE_HTML)
    positions = VanguardScraper(_config(), _settings()).scrape_positions(page)
    assert len(positions) == 3
    assert page.locator(".vanguard-walkthrough-popover").count() == 0


@pytest.mark.parametrize("blocking", [False, True])
def test_unclickable_walkthrough(
    page: Page, monkeypatch: pytest.MonkeyPatch, blocking: bool
) -> None:
    page.set_content(
        _FIXTURE_HTML
        + """
        <div class="vanguard-walkthrough-popover" role="dialog">
          <button class="driver-popover-next-btn" style="pointer-events:none">Got it</button>
        </div>
        """
    )
    if blocking:
        page.add_style_tag(content="[role=dialog] {position:fixed;inset:0;z-index:10}")
    prompts = []

    def dismiss_manually(prompt: str) -> str:
        prompts.append(prompt)
        page.locator("[role=dialog]").evaluate("dialog => dialog.remove()")
        return ""

    monkeypatch.setattr("builtins.input", dismiss_manually)
    positions = VanguardScraper(_config(), _settings()).scrape_positions(page)
    assert len(positions) == 3
    assert len(prompts) == int(blocking)


@pytest.mark.parametrize(
    "marker",
    ["<h1>Holdings All accounts</h1>", "<a>Logoff</a>", "<main></main>"],
)
def test_cached_holdings_without_expand_button(
    page: Page, monkeypatch: pytest.MonkeyPatch, marker: str
) -> None:
    monkeypatch.setattr("position_tracker.scrapers.vanguard._HOLDINGS_CHECK_MS", 500)
    page.route(_POSITIONS_URL, lambda route: route.fulfill(content_type="text/html", body=marker))
    scraper = VanguardScraper(_config(), _settings())
    assert scraper.is_logged_in(page)
    page.evaluate("window.originalPage = true")
    with pytest.raises(ValueError, match="Expand all"):
        scraper.scrape_positions(page)
    assert page.evaluate("window.originalPage") is True


def test_cached_session_with_login_form_stays_on_page(
    page: Page, monkeypatch: pytest.MonkeyPatch
) -> None:
    page.route(
        _POSITIONS_URL,
        lambda route: route.fulfill(content_type="text/html", body="<input type=password>"),
    )
    scraper = VanguardScraper(_config(), _settings())
    assert not scraper.is_logged_in(page)

    def login(prompt: str) -> str:
        assert page.url == _POSITIONS_URL
        page.set_content(_FIXTURE_HTML)
        return ""

    monkeypatch.setattr("builtins.input", login)
    scraper.wait_for_manual_login(page)
    assert len(scraper.scrape_positions(page)) == 3


@pytest.mark.parametrize("layout", ["closed", "iframe"])
def test_embedded_holdings(page: Page, layout: str) -> None:
    if (
        layout == "closed"
        and page.context.browser
        and page.context.browser.browser_type.name != "chromium"
    ):
        pytest.skip("Closed-root support uses Chromium DOM search")
    page.route(
        _POSITIONS_URL,
        lambda route: route.fulfill(
            content_type="text/html; charset=utf-8", body="<h1>Holdings</h1><div id=host></div>"
        ),
    )
    page.goto(_POSITIONS_URL)
    if layout == "closed":
        page.evaluate(
            """html => {
            const root = document.querySelector('#host').attachShadow({mode:'closed'});
            root.innerHTML = html;
        }""",
            _FIXTURE_HTML.replace("document.querySelector", "this.getRootNode().querySelector"),
        )
    else:
        frame = page.evaluate_handle("document.body.appendChild(document.createElement('iframe'))")
        page.frames[1].set_content(_FIXTURE_HTML)
        frame.dispose()
    positions = VanguardScraper(_config(), _settings()).scrape_positions(page)
    assert [p.symbol for p in positions] == ["VFIAX", "AAPL", "VMFXX"]
    assert page.evaluate("document.querySelector('#host').shadowRoot === null")


@pytest.fixture
def cached_tracker(page: Page, monkeypatch: pytest.MonkeyPatch) -> None:
    from unittest.mock import MagicMock

    from position_tracker import keychain, runner

    store: dict[str, str] = {}
    monkeypatch.setattr(keyring, "get_password", lambda service, user: store.get(user))
    monkeypatch.setattr(
        keyring, "set_password", lambda service, user, value: store.update({user: value})
    )
    playwright = MagicMock()
    browser = playwright.return_value.__enter__.return_value.chromium.launch.return_value
    browser.new_context.return_value = page.context
    monkeypatch.setattr(runner, "sync_playwright", playwright)
    monkeypatch.setattr(runner, "load_firm_config", lambda *args: _config())
    monkeypatch.setattr(page.context, "new_page", lambda: page)
    keychain.save_session("vanguard", dict(page.context.storage_state()))


@pytest.mark.parametrize("manual", [True, False])
def test_walkthrough_state_survives_failed_extraction(
    page: Page, monkeypatch: pytest.MonkeyPatch, manual: bool, cached_tracker: None
) -> None:
    from position_tracker import keychain, runner

    html = (
        _CONTROLS
        + """
    <div class="vanguard-walkthrough-popover" role="dialog" style="position:fixed;inset:0">
      <button class="driver-popover-next-btn" onclick="
        document.cookie='tour=done; path=/';
        localStorage.setItem('tour', 'done');
        this.parentElement.remove()">Got it</button>
    </div>
    """
    )
    if manual:
        html += "<style>button.driver-popover-next-btn {pointer-events:none}</style>"
        monkeypatch.setattr(
            "builtins.input",
            lambda prompt: page.evaluate(
                "document.querySelector('.driver-popover-next-btn').click()"
            ),
        )
    page.route(_POSITIONS_URL, lambda route: route.fulfill(content_type="text/html", body=html))
    with pytest.raises(SystemExit, match="No account containers"):
        runner.run_track("vanguard", _settings())
    saved = keychain.load_session("vanguard", 3600)
    assert saved is not None
    assert saved["cookies"][0]["name"] == "tour"
    assert saved["origins"][0]["localStorage"] == [{"name": "tour", "value": "done"}]


def test_walkthrough_reveals_closed_holdings(page: Page) -> None:
    if page.context.browser and page.context.browser.browser_type.name != "chromium":
        pytest.skip("Closed-root support uses Chromium DOM search")
    page.set_content("""
        <h1>Holdings</h1><div id="host"></div>
        <div class="vanguard-walkthrough-popover" role="dialog">
          <button class="driver-popover-next-btn">Got it</button>
        </div>""")
    page.evaluate(
        """html => {
        document.querySelector("button").onclick = event => {
            event.target.parentElement.remove();
            const root = document.querySelector('#host').attachShadow({mode:'closed'});
            root.innerHTML = html;
        };
    }""",
        _FIXTURE_HTML.replace("document.querySelector", "this.getRootNode().querySelector"),
    )
    assert len(VanguardScraper(_config(), _settings()).scrape_positions(page)) == 3


def test_layout_report_excludes_page_data(page: Page) -> None:
    import json

    script = (Path(__file__).resolve().parents[2] / "scripts/vanguard-layout.js").read_text()
    result = page.evaluate(
        """script => {
        const root = document.body.attachShadow({mode:'closed'});
        root.innerHTML = '<div class="account-accordion-controls" data-testid="account-id:test">' +
            '<button id="private">Expand all</button>Confidential</div>';
        const $0 = root.querySelector('button');
        return eval(script);
    }""",
        script,
    )
    report = json.loads(result)
    assert report["boundariesInnerToOuter"] == ["closed"]
    assert report["exactText"] and report["insideControls"]
    assert all(isinstance(v, bool) for k, v in report.items() if k != "boundariesInnerToOuter")


def test_account_layout_excludes_private_attributes_and_text(page: Page) -> None:
    from position_tracker.scrapers.vanguard_dom import describe_accounts

    page.set_content("""
        <main><c11n-web-v1-accordion data-testid="secret">
          <h3>Private Name</h3><button aria-expanded="true">12345678</button>
          <private-tag><table><tr><td class="holding-ticker">SECRET</td></tr></table></private-tag>
        </c11n-web-v1-accordion></main>
    """)
    layout = describe_accounts(page.main_frame)
    assert "table[ticker] < custom[ticker] < c11n-web-v1-accordion[testId,toggle,heading" in layout
    for private in ("Private", "12345678", "secret", "SECRET", "private-tag"):
        assert private not in layout


def test_cached_login_connects_closed_controls_before_scraping(page: Page) -> None:
    if page.context.browser and page.context.browser.browser_type.name != "chromium":
        pytest.skip("Closed-root support uses Chromium DOM search")
    html = (
        """<div id="host"></div><script>
        document.querySelector('#host').attachShadow({mode:'closed'}).innerHTML =
        `"""
        + _CONTROLS
        + """`;
        </script>"""
    )
    page.route(_POSITIONS_URL, lambda route: route.fulfill(content_type="text/html", body=html))
    scraper = VanguardScraper(_config(), _settings())
    assert scraper.is_logged_in(page)
    assert page.locator(".account-accordion-controls").is_visible()


def test_expand_replaces_closed_holdings_root(page: Page) -> None:
    if page.context.browser and page.context.browser.browser_type.name != "chromium":
        pytest.skip("Closed-root support uses Chromium DOM search")
    page.set_content("<h1>Holdings</h1><div id=host></div>")
    page.evaluate(
        """([controls, html]) => {
        const host = document.querySelector("#host");
        const root = host.attachShadow({mode:"closed"});
        root.innerHTML = controls;
        root.querySelectorAll("button")[1].onclick = () => {
                const next = document.createElement("div");
                host.replaceWith(next);
                const expanded = next.attachShadow({mode:"closed"});
                expanded.innerHTML = html;
                const template = expanded.querySelector("#accounts");
                template.replaceWith(template.content);
                expanded.querySelectorAll("button")[1].disabled = true;
            };
    }""",
        [_CONTROLS, _FIXTURE_HTML],
    )
    assert len(VanguardScraper(_config(), _settings()).scrape_positions(page)) == 3


def test_holdings_structure_without_tables_is_redacted(page: Page) -> None:
    from position_tracker.scrapers.vanguard_dom import describe_holdings

    page.set_content("""
        <main class="investments-page">
          <c11n-web-v1-accordion-group>
            <private-name data-testid="account-id:12345678">
              <button aria-expanded="true">Sensitive Name</button>
              <div role="grid" class="balance">$12345</div>
            </private-name>
          </c11n-web-v1-accordion-group>
        </main>
    """)
    assert describe_holdings(page.main_frame) == (
        "main(c11n-web-v1-accordion-group(custom[testId,account](button[expanded] div[grid])))"
    )


@pytest.mark.parametrize(
    "attribute,slot", [("account-id", "header"), ("data-account-id", "heading")]
)
def test_new_accordion_with_summary_and_positions(page: Page, attribute: str, slot: str) -> None:
    html = (
        _CONTROLS
        + f"""
    <template id="accounts">
      <c11n-web-v1-accordion-group>
        <c11n-web-v1-accordion {attribute}="123">
          <h2 slot="{slot}"><custom-name>IRA — …5678</custom-name></h2>
          <div><table><tbody><tr><td>$999</td></tr></tbody></table></div>
          <div><table>
            <thead><tr><th>Symbol</th><th>Current balance</th><th>Shares</th></tr></thead>
            <tbody><tr><th scope="row"><span class="holding-ticker">XYZ</span>
              <span class="holding-name__text">Test Fund</span></th>
              <td>$25</td><td>5</td></tr></tbody>
          </table></div>
        </c11n-web-v1-accordion>
      </c11n-web-v1-accordion-group>
    </template>"""
    )
    page.set_content(html)
    positions = VanguardScraper(_config(), _settings()).scrape_positions(page)
    assert len(positions) == 1
    position = positions[0]
    assert (position.account_name, position.account_number) == ("IRA", "...5678")
    assert (position.symbol, position.value, position.shares) == ("XYZ", 25, 5)


def test_new_accordion_unknown_table_reports_only_structure(page: Page) -> None:
    page.set_content(
        _CONTROLS
        + """
        <c11n-web-v1-accordion account-id="secret">
          <h2 slot="header">Private Name — IRA — 12345678</h2>
          <table><thead><tr><th>Secret Column</th><th>Market value</th></tr></thead>
          <tbody><tr><td>$999</td></tr></tbody></table>
        </c11n-web-v1-accordion>"""
    )
    with pytest.raises(ValueError, match="market value") as failure:
        VanguardScraper(_config(), _settings()).scrape_positions(page)
    for private in ("secret", "private", "12345678", "999"):
        assert private not in str(failure.value).lower()


@pytest.mark.parametrize("during_check", [True, False])
def test_late_login_redirect_keeps_tab_open(
    page: Page,
    monkeypatch: pytest.MonkeyPatch,
    cached_tracker: None,
    tmp_path: Path,
    during_check: bool,
) -> None:
    from position_tracker import runner

    page.route(_POSITIONS_URL, _fulfill_positions_page)
    checks = 0
    prompts = 0
    original_check = VanguardScraper._check_page

    def redirect_once(tab: Page) -> None:
        nonlocal checks
        checks += 1
        if checks == (1 if during_check else 2):
            tab.evaluate("history.replaceState(null, '', '/login')")
            tab.set_content('<input type="password">')
        original_check(tab)

    def complete_login(prompt: str) -> str:
        nonlocal prompts
        prompts += 1
        assert prompts <= 2
        assert page.url.endswith("/login")
        assert not page.is_closed()
        if prompts == 2:
            page.goto(_POSITIONS_URL)
        return ""

    monkeypatch.setattr(VanguardScraper, "_check_page", staticmethod(redirect_once))
    monkeypatch.setattr("builtins.input", complete_login)
    settings = _settings().model_copy(update={"output_dir": tmp_path})
    result = runner.run_track("vanguard", settings)
    assert result.is_file()
    assert prompts == 2


def test_slotted_account_label_excludes_summary_and_internal_id(
    page: Page, capsys: pytest.CaptureFixture[str]
) -> None:
    html = (
        _FIXTURE_HTML.replace(
            '<div data-testid="account-id:111111111111111">',
            '<c11n-web-v1-accordion data-account-id="111111111111111" open>',
        )
        .replace(
            '<span class="c11n-accordion__heading">\n'
            "    Test Person — Traditional IRA Brokerage Account — 12345678*\n  </span>",
            """<h2 slot="header"><secure-site-v1-account-accordion-header>
          <secure-site-v1-account-name slot="label">
            Test Person – Traditional IRA Brokerage Account – 12345678*
          </secure-site-v1-account-name>
          <secure-site-v1-account-totals slot="summary">$9,876.54</secure-site-v1-account-totals>
        </secure-site-v1-account-accordion-header></h2>""",
        )
        .replace("</div>", "</c11n-web-v1-accordion>", 1)
    )
    html = html.replace(
        '<template id="accounts">',
        """
        <template id="accounts">
        <c11n-web-v1-accordion data-account-id="987654321" open>
          <h2 slot="header"><secure-site-v1-account-accordion-header>
            <secure-site-v1-account-name slot="label">Test – SEP-IRA</secure-site-v1-account-name>
            <secure-site-v1-account-totals slot="summary">$1,234.56</secure-site-v1-account-totals>
          </secure-site-v1-account-accordion-header></h2>
          <table></table><table></table>
        </c11n-web-v1-accordion>""",
    )
    page.set_content(html)
    positions = VanguardScraper(_config(), _settings()).scrape_positions(page)
    output = capsys.readouterr().out
    assert "Skipping Vanguard account view without a number: Test – SEP-IRA" in output
    assert "Test Person — SEP-IRA" in output
    for private in ("987654321", "1,234.56", "12345678", "9,876.54"):
        assert private not in output
    assert len(positions) == 3
    assert positions[0].account_name == "Test Person — Traditional IRA Brokerage Account"
    assert positions[0].account_number == "...5678"
    assert positions[2].account_number == "...5678"


def test_full_account_name_in_shadow_root_overrides_short_label(page: Page) -> None:
    page.set_content(_FIXTURE_HTML)
    page.evaluate("""() => {
        const account = document.querySelector('#accounts').content.querySelector('[data-testid]');
        account.querySelector('span').outerHTML = `
          <h2 slot="header">
            <secure-site-v1-account-name slot="label">Test – SEP-IRA</secure-site-v1-account-name>
            <span slot="summary">$9,876.54</span>
          </h2>`;
        account.querySelector('secure-site-v1-account-name').attachShadow({mode:'open'}).innerHTML =
          `<slot></slot><div hidden class="account-accordion__full-account-name">
              Test Person — SEP-IRA Brokerage Account — 00001234
           </div>`;
    }""")
    positions = VanguardScraper(_config(), _settings()).scrape_positions(page)
    assert len(positions) == 3
    for position in (positions[0], positions[2]):
        assert position.account_name == "Test Person — SEP-IRA Brokerage Account"
        assert position.account_number == "...1234"


def test_sortable_holdings_in_closed_root_with_settlement_summary(page: Page) -> None:
    if page.context.browser and page.context.browser.browser_type.name != "chromium":
        pytest.skip("Closed-root support uses Chromium DOM search")
    page.set_content("<h1>Holdings</h1><div id=host></div>")
    html = (
        _CONTROLS
        + """
    <c11n-web-v1-accordion data-account-id="9001" open>
      <h2 slot="header"><secure-site-v1-account-name slot="label">
        Sample — IRA
      </secure-site-v1-account-name></h2>
      <div class="account-accordion__body">
        <div class="account-accordion__full-account-name">Sample — IRA — 00001234</div>
        <table><tbody><tr><th>Settlement fund</th><td>$23.45</td></tr></tbody></table>
        <table>
          <thead>
            <tr aria-hidden="true"><td></td><th scope="colgroup">Other</th></tr>
            <tr>
              <th scope="col"><sort-label>Symbol</sort-label></th>
              <th scope="col"><sort-label>Name</sort-label></th>
              <th scope="col"><sort-label>Current balance</sort-label></th>
              <th scope="col"><sort-label>Quantity</sort-label></th>
              <th scope="col">Price</th>
            </tr>
          </thead>
          <tbody>
            <tr>
              <th scope="row"><c11n-web-v1-link><a href="/holding-details/9001">VMFXX</a>
              </c11n-web-v1-link></th>
          <td><div><span>Sample cash fund</span><fund-badge>Settlement fund</fund-badge></div></td>
              <td>$23.45</td><td>23.45</td><td>$1</td>
            </tr>
            <tr>
              <th scope="row"><a href="/holding-details/9001">XYZ</a></th>
              <td><div><span>Sample stock</span></div></td>
              <td>$1,250.00</td><td>2.5</td><td>$500</td>
            </tr>
          </tbody>
          <tfoot><tr><td>Total</td><td></td><td>$1,273.45</td></tr></tfoot>
        </table>
      </div>
    </c11n-web-v1-accordion>"""
    )
    page.evaluate(
        """html => {
        const root = document.querySelector("#host").attachShadow({mode:"closed"});
        root.innerHTML = html;
        for (const el of root.querySelectorAll("sort-label")) {
            el.attachShadow({mode:"open"}).innerHTML = "<button><slot></slot></button>";
        }
    }""",
        html,
    )
    positions = VanguardScraper(_config(), _settings()).scrape_positions(page)
    assert [(p.symbol, p.asset_name, p.value, p.shares) for p in positions] == [
        ("VMFXX", "Sample cash fund", 23.45, 23.45),
        ("XYZ", "Sample stock", 1250, 2.5),
    ]
    assert all(p.account_number == "...1234" for p in positions)
