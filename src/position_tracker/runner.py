from pathlib import Path
from typing import Any, cast

import click
from playwright.sync_api import BrowserContext, Page, StorageState, ViewportSize, sync_playwright
from playwright.sync_api import Error as PlaywrightError

from position_tracker import keychain
from position_tracker.csv_writer import output_path, write_positions_csv
from position_tracker.firm_config import load_firm_config
from position_tracker.scrapers import SCRAPERS
from position_tracker.scrapers.base import LoginRequired
from position_tracker.settings import Settings, load_settings

# Wide enough that firms' data grids (e.g. Fidelity's ag-Grid positions table)
# render every column instead of horizontally virtualizing off-screen ones.
_VIEWPORT: ViewportSize = {"width": 2400, "height": 1400}


def _save_walkthrough_state(
    firm: str, context: BrowserContext, previous: dict[str, Any], ttl_seconds: int
) -> None:
    try:
        current = dict(context.storage_state())
        if current == previous:
            click.echo("No cookie or local storage changes detected.")
        elif keychain.update_session(firm, previous, current, ttl_seconds):
            click.echo("Updated browser state in the keychain after walkthrough.")
        else:
            click.echo("Skipped update because the cached session expired or changed.")
    except Exception:
        # Preserve the scrape result and keep browser/keychain errors private.
        click.echo("Could not save updated walkthrough state to the keychain.", err=True)


def run_track(firm: str, settings: Settings | None = None, *, force_login: bool = False) -> Path:
    settings = settings or load_settings()

    scraper_cls = SCRAPERS.get(firm)
    if scraper_cls is None:
        supported = ", ".join(sorted(SCRAPERS))
        raise SystemExit(f"Unknown firm '{firm}'. Supported firms: {supported}")

    config = load_firm_config(firm, settings.config_dir)
    scraper = scraper_cls(config, settings)

    if force_login:
        keychain.clear_session(firm)

    session_state = (
        None if force_login else keychain.load_session(firm, settings.session_ttl_seconds)
    )
    storage_state = cast(StorageState, session_state) if session_state is not None else None

    # Always run visibly. Headless session reuse was rejected outright by
    # Fidelity's bot defenses (net::ERR_HTTP2_PROTOCOL_ERROR) even with a
    # valid cached session -- retrying automated connection attempts risks
    # looking more suspicious, not less, so we don't try headless at all.
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=False)
        context = browser.new_context(storage_state=storage_state, viewport=_VIEWPORT)
        page = context.new_page()

        crashed = False

        def record_crash(_page: Page) -> None:
            nonlocal crashed
            crashed = True

        page.on("crash", record_crash)
        stage = "checking the cached login"
        try:
            try:
                use_cache = session_state is not None
                while True:
                    try:
                        if not use_cache or not scraper.is_logged_in(page):
                            use_cache = False
                            stage = "waiting for manual login"
                            scraper.wait_for_manual_login(page)
                            session_state = dict(context.storage_state())
                            keychain.save_session(firm, session_state)

                        stage = "reading positions"
                        positions = scraper.scrape_positions(page)
                        break
                    except LoginRequired:
                        # A cached session can expire between verification and extraction.
                        # Keep the current tab and allow one human login, never auto-retry.
                        scraper.session_needs_update = False
                        if not use_cache:
                            raise
                        use_cache = False
                        click.echo("Cached session expired. Continue in the open browser.")
            finally:
                # Walkthrough preferences can change even if holdings extraction fails.
                if scraper.session_needs_update and session_state is not None:
                    _save_walkthrough_state(
                        firm, context, session_state, settings.session_ttl_seconds
                    )
        except Exception as exc:
            if isinstance(exc, PlaywrightError) and (
                crashed or page.is_closed() or not browser.is_connected()
            ):
                target = "tab closed" if browser.is_connected() else "browser disconnected"
                if crashed:
                    target = "tab crashed"
                raise SystemExit(
                    f"Failed to scrape {firm}: {target} while {stage}. No positions were written."
                ) from None
            raise SystemExit(f"Failed to scrape {firm}: {exc}") from exc
        finally:
            browser.close()

    if scraper.ignored_accounts:
        ignored = ", ".join(scraper.ignored_accounts)
        click.echo(f"Ignored accounts with no account number: {ignored}")

    if not positions:
        raise SystemExit(f"No positions found for {firm}; refusing to write an empty CSV.")

    path = output_path(firm, settings.output_dir)
    write_positions_csv(positions, path)
    return path
