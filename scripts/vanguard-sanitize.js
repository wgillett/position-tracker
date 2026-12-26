// Expand all, inspect anything inside Holdings, then run this in DevTools Console.
// Build a new text-only schematic. Never serialize the original HTML.
(() => {
  let main;
  for (let el = typeof $0 === "undefined" ? null : $0; el; el = el.getRootNode().host) {
    main = el.closest?.("main.investments-page");
    if (main) break;
  }
  if (!main) return "Inspect an element inside Holdings, such as Expand all, and try again.";

  // Sample one expanded account. Keep the summary and holdings tables together.
  const accounts = [...main.querySelectorAll("c11n-web-v1-accordion")];
  const account = accounts.find(a => a.querySelector("table tbody th[scope=row]"))
    || accounts.find(a => a.querySelector("table"));
  if (!account) return "No account tables found. Expand all and wait for Holdings to load.";

  // Values are selected from dictionaries below. No arbitrary DOM strings are emitted.
  const words = s => new Set(s.trim().split(/\s+/));
  const tags = words(`
    div section article header footer span p h1 h2 h3 h4 h5 h6 a button slot
    strong small b em label ul ol li dl dt dd br table caption thead tbody tfoot
    tr th td colgroup col c11n-web-v1-accordion c11n-web-v1-link
    secure-site-v1-account-accordion-header secure-site-v1-account-name
    secure-site-v1-account-totals secure-site-v1-account-group-actions app-settlement-fund
  `);
  const skip = words("script style template link meta svg img picture iframe object embed form input textarea select canvas video audio noscript");
  const classes = words(`
    account-accordion account-accordion__body account-accordion__full-account-name
    holding-ticker holding-name__text holding-name ticker symbol quantity balance
    sr-only visually-hidden c11n-accordion__heading
  `);
  const attrs = {
    slot: words("header heading label summary content body title description"),
    role: words("row rowheader columnheader grid table cell gridcell link button heading"),
    scope: words("row col rowgroup colgroup"),
    "aria-expanded": words("true false"),
    "aria-hidden": words("true false"),
    "aria-sort": words("ascending descending none"),
    "data-testid": words("quantity-column current-balance-column symbol-column price-column settlementFundName settlement-fund-balance")
  };
  const labels = new Set([
    "symbol", "ticker", "name", "fund name", "investment", "investment name",
    "description", "asset class", "price", "share price", "quantity", "shares",
    "balance", "current balance", "value", "market value", "current value",
    "total value", "current market value", "price change", "change", "day change",
    "today's change", "gain/loss", "unrealized gain/loss", "cost basis",
    "settlement fund", "(settlement fund)", "available balance", "total", "actions"
  ]);
  function classify(text) {
    const value = text.trim().toLowerCase().replace(/\s+/g, " ");
    if (!value) return "";
    if (labels.has(value)) return value;
    if (/^[-(]?\$[\d,.]+\)?$/.test(value)) return "[money]";
    if (/^[-+()\d,.]+%$/.test(value)) return "[percent]";
    if (/^[-+()\d,.]+$/.test(value)) return "[number]";
    return "[text]";
  }
  const lines = ["Holdings structure — sanitized sample, one account"];
  function render(el, depth) {
    if (depth > 40 || skip.has(el.localName)) return;
    const indent = "  ".repeat(depth);
    const tag = tags.has(el.localName) ? el.localName :
      (el.localName.includes("-") ? "custom-element" : "other");
    const fields = [];
    for (const [key, allowed] of Object.entries(attrs)) {
      const value = el.getAttribute(key);
      if (value !== null) fields.push(key + "=" + (allowed.has(value) ? value : "[redacted]"));
    }
    for (const key of ["account-id", "data-account-id", "hidden", "open", "disabled"]) {
      if (el.hasAttribute(key)) fields.push(key);
    }
    for (const name of classes) if (el.classList.contains(name)) fields.push("." + name);
    if (el.matches("a[href*='holding-details']")) fields.push("[holding-link]");
    for (const key of ["aria-label", "title"]) {
      const value = classify(el.getAttribute(key) || "");
      if (labels.has(value)) fields.push(key + "=" + value);
    }
    lines.push(indent + "<" + [tag, ...fields].join(" ") + ">");
    if (el.shadowRoot) {
      lines.push(indent + "  #open-shadow-root");
      for (const child of el.shadowRoot.children) render(child, depth + 2);
    }
    const seen = new Set();
    for (const child of el.childNodes) {
      if (child.nodeType === 3) {
        const token = classify(child.textContent);
        if (token) lines.push(indent + "  " + token);
      } else if (child.nodeType === 1) {
        // Avoid disclosing the number of positions or generating huge samples.
        if (tag === "tbody" && child.localName === "tr") {
          const kind = child.querySelector("th[scope=row]") ? "holding" :
            child.querySelector("th[scope=colgroup]") ? "category" :
            /settlement fund/i.test(child.textContent) ? "settlement" : "other";
          if (seen.has(kind)) continue;
          seen.add(kind);
        }
        render(child, depth + 1);
      }
    }
    lines.push(indent + "</" + tag + ">");
  }
  render(account, 0);
  const url = URL.createObjectURL(new Blob([lines.join("\n")], {type: "text/plain;charset=utf-8"}));
  const download = document.createElement("a");
  download.href = url;
  download.download = "vanguard-layout-sanitized.txt";
  download.click();
  setTimeout(() => URL.revokeObjectURL(url), 30000);
  return "Requested download of vanguard-layout-sanitized.txt. Review before sharing.";
})();
