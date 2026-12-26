"""Chromium fallback for Vanguard's closed Holdings component."""

from typing import Any

from playwright.sync_api import Frame, Locator, Page

# Only Playwright's isolated world gets a reference to the enclosing roots.
# Leave the website's own DOM access and unrelated components unchanged.
_CONNECT_ROOTS = """
function(selector) {
    if (!this.matches(selector)) return false;
    let root = this.getRootNode();
    while (root.host) {
        if (root.host.shadowRoot === null) {
            Object.defineProperty(root.host, 'shadowRoot', {value: root, configurable: true});
        }
        root = root.host.getRootNode();
    }
    return true;
}
"""


def connect_holdings(page: Page, controls: str) -> bool:
    """Find the controls with Chromium and make their ancestors traversable by locators."""
    browser = page.context.browser
    if browser is None or browser.browser_type.name != "chromium":
        return False
    session = page.context.new_cdp_session(page)
    try:
        frame_id = session.send("Page.getFrameTree")["frameTree"]["frame"]["id"]
        worlds: list[int] = []

        def record_world(event: dict[str, Any]) -> None:
            context = event["context"]
            data = context.get("auxData", {})
            if (
                data.get("frameId") == frame_id
                and data.get("type") == "isolated"
                and context["name"].startswith("__playwright_utility_world")
            ):
                worlds.append(context["id"])

        session.on("Runtime.executionContextCreated", record_world)
        session.send("Runtime.enable")
        session.send("DOM.enable")
        session.send("DOM.getDocument", {"depth": 0})
        result = session.send("DOM.performSearch", {"query": controls})
        if result["resultCount"] != 1 or len(worlds) != 1:
            return False
        nodes = session.send(
            "DOM.getSearchResults",
            {"searchId": result["searchId"], "fromIndex": 0, "toIndex": 1},
        )
        node = session.send(
            "DOM.resolveNode", {"nodeId": nodes["nodeIds"][0], "executionContextId": worlds[0]}
        )
        response = session.send(
            "Runtime.callFunctionOn",
            {
                "objectId": node["object"]["objectId"],
                "functionDeclaration": _CONNECT_ROOTS,
                "arguments": [{"value": controls}],
            },
        )
        return response["result"].get("value") is True
    finally:
        session.detach()


def describe_accounts(frame: Frame) -> str:
    """Report only fixed structural labels. Never return DOM text or attribute values."""
    return str(
        frame.locator("table").evaluate_all("""
        tables => {
            const kinds = [
                "c11n-web-v1-accordion-group", "c11n-web-v1-accordion",
                "c11n-web-v1-accordion-item", "secure-site-v1-account",
                "secure-site-v1-account-accordion", "secure-site-v1-account-holdings",
                "secure-site-v1-holdings-table", "main", "section", "article", "div"
            ];
            const probes = {
                testId: "[data-testid]",
                accountId: "[account-id], [data-account-id]",
                toggle: "[aria-expanded]",
                heading: "h1,h2,h3,h4,h5,h6,[role=heading]",
                header: "[slot=header],[slot=heading]",
                expanded: "[expanded],[aria-expanded=true]",
                collapsed: "[aria-expanded=false]",
                ticker: ".holding-ticker",
                row: "tbody th[scope=row]",
                quantity: "[data-testid=quantity-column]",
                balance: "[data-testid=current-balance-column]",
                settlement: "[data-testid=settlementFundName],app-settlement-fund"
            };
            const paths = new Set();
            for (const table of tables) {
                const path = [];
                let el = table;
                while (el && path.length < 14) {
                    const tag = kinds.find(k => el.localName === k) ||
                        (el === table ? "table" : el.localName.includes("-") ? "custom" : "other");
                    const features = Object.entries(probes)
                        .filter(([, css]) => el.matches(css) || el.querySelector(css))
                        .map(([name]) => name);
                    path.push(tag + (features.length ? "[" + features.join(",") + "]" : ""));
                    if (el.localName === "main") break;
                    if (!el.parentElement && el.getRootNode().host) path.push("shadow");
                    el = el.parentElement || el.getRootNode().host;
                }
                paths.add(path.join(" < "));
                if (paths.size === 3) break;
            }
            return [...paths].join(" | ") || "no tables";
        }
    """)
    )


def describe_holdings(frame: Frame) -> str:
    """Summarize one representative branch per layout, including pages without tables."""
    main = frame.locator("main.investments-page").first
    if not main.count():
        return "investments main missing"
    return str(
        main.evaluate("""
        main => {
            const tags = new Set([
                "main", "div", "section", "article", "header", "button", "span",
                "h1", "h2", "h3", "h4", "table", "iframe", "slot",
                "c11n-web-v1-accordion-group", "c11n-web-v1-accordion",
                "c11n-web-v1-accordion-item", "secure-site-v1-account-group-header",
                "secure-site-v1-account-group-actions", "secure-site-v1-account",
                "secure-site-v1-account-accordion", "secure-site-v1-account-holdings",
                "secure-site-v1-holdings-table", "app-settlement-fund"
            ]);
            const checks = {
                testId: "[data-testid]", account: "[data-testid^='account-id:']",
                idAttr: "[account-id],[data-account-id]", heading: "[role=heading]",
                toggle: "[aria-controls]", expanded: "[expanded],[aria-expanded=true]",
                collapsed: "[aria-expanded=false]", busy: "[aria-busy=true],[data-is-loading=true]",
                hidden: "[hidden],[aria-hidden=true]", grid: "[role=grid],[role=table]",
                headerSlot: "[slot=header],[slot=heading]", row: "[role=row]",
                controls: ".account-accordion-controls", alert: "[role=alert]"
            };
            let budget = 4000;
            function shape(el, depth) {
                const tag = tags.has(el.localName) ? el.localName :
                    (el.localName.includes("-") ? "custom" : "other");
                const flags = Object.entries(checks).filter(([,s]) => el.matches(s))
                    .map(([name]) => name);
                const label = tag + (flags.length ? "[" + flags.join(",") + "]" : "");
                if (!depth || tag === "table" || tag === "button") return label;
                const branches = new Set();
                for (const child of el.children) {
                    if (--budget < 0) { branches.add("..."); break; }
                    if (child.matches("style,script,svg,link,template")) continue;
                    branches.add(shape(child, depth - 1));
                }
                return label + (branches.size ? "(" + [...branches].join(" ") + ")" : "");
            }
            return shape(main, 10).slice(0, 1800);
        }
    """)
    )


def describe_accordion(account: Locator) -> str:
    """Classify header and table structure inside the account's own DOM tree."""
    return str(
        account.evaluate(r"""
    account => {
        const heading = account.querySelector("h2, .c11n-accordion__heading");
        const text = heading?.innerText || "";
        const labels = ["symbol", "name", "investment", "fund", "price", "quantity",
            "shares", "balance", "current balance", "market value", "value",
            "current value", "total value", "description", "ticker", "asset class"];
        const tables = Array.from(account.querySelectorAll("table"), table => {
            const headers = Array.from(table.querySelectorAll("thead tr:first-child > *"), cell => {
                const normalized = cell.innerText.trim().toLowerCase().replace(/\s+/g, " ");
                return labels.find(label => label === normalized) || "?";
            });
            const flags = {
                rowHeader: "tbody th[scope=row]", dataCells: "tbody td",
                ticker: ".holding-ticker", name: ".holding-name__text",
                link: "a[href*='holding-details']", settlement: "[data-testid=settlementFundName]"
            };
            const markers = Object.keys(flags).filter(k => table.querySelector(flags[k]));
            return {headers, markers};
        });
        return JSON.stringify({
            headerSlot: !!heading?.matches("[slot=header]"),
            headingSlot: !!heading?.matches("[slot=heading]"),
            hasDigits: /\d{4}/.test(text), hasDash: text.includes("—"),
            multiline: text.trim().includes("\n"), tables
        });
    }
    """)
    )
