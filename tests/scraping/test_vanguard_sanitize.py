from pathlib import Path

from playwright.sync_api import Page

_SCRIPT = (Path(__file__).resolve().parents[2] / "scripts/vanguard-sanitize.js").read_text()


def test_sanitized_download_from_closed_root(page: Page) -> None:
    page.set_content("<div id=host></div>")
    with page.expect_download() as pending:
        page.evaluate(
            """script => {
            const root = document.querySelector('#host').attachShadow({mode:'closed'});
            root.innerHTML = `
              <main class="investments-page"><button>Expand all</button>
                <c11n-web-v1-accordion data-account-id="123456789">
                  <private-identifier class="private-name" data-testid="private-test">
                    Private Person — IRA — 987654321
                  </private-identifier>
                  <input value="secret"><!-- hidden secret -->
                  <table><thead><tr><th aria-label="Quantity">Quantity</th></tr></thead>
                    <tbody><tr><th scope="row"><a href="/holding-details/123?token=secret"
                      onclick="secret()" title="private">ABCXYZ</a></th><td>$4,567.89</td></tr>
                      <tr><th scope="row">SECOND</th></tr></tbody>
                  </table>
                </c11n-web-v1-accordion>
              </main>`;
            const $0 = root.querySelector('button');
            root.querySelector('private-identifier').attachShadow({mode:'open'}).innerHTML =
                '<span>Private</span><span>Current balance</span>';
            return eval(script);
        }""",
            _SCRIPT,
        )
    download = pending.value
    assert download.suggested_filename == "vanguard-layout-sanitized.txt"
    text = download.path().read_text()
    for forbidden in ("private", "secret", "123", "987", "abcxyz", "567", "onclick", "href", "ira"):
        assert forbidden not in text.lower()
    for marker in ("[holding-link]", "[money]", "quantity", "#open-shadow-root", "current balance"):
        assert marker in text
    assert text.count("scope=row") == 1


def test_sanitizer_requires_holdings_selection(page: Page) -> None:
    result = page.evaluate("script => {const $0 = document.body; return eval(script)}", _SCRIPT)
    assert result.startswith("Inspect an element inside Holdings")
