// In DevTools Elements, inspect the Expand all button, then run in Console.
// Read-only. Only fixed labels and booleans are returned.
(() => {
  const button = $0?.closest("button, [role=button], a");
  if (!button) return "Select the Expand all button in Elements first.";
  const root = button.getRootNode();
  const boundaries = [];
  for (let r = root; r.host; r = r.host.getRootNode()) {
    boundaries.push(r.mode === "closed" ? "closed" : "open");
  }
  const has = selector => !!root.querySelector(selector);
  return JSON.stringify({
    boundariesInnerToOuter: boundaries,
    inFrame: button.ownerDocument.defaultView !== window.top,
    nativeButton: button.matches("button"),
    exactText: button.textContent.trim().replace(/\s+/g, " ") === "Expand all",
    ariaLabel: button.getAttribute("aria-label") === "Expand all",
    disabled: button.matches(":disabled, [aria-disabled=true]"),
    insideControls: !!button.closest(".account-accordion-controls"),
    insideGroupActions: !!button.closest("secure-site-v1-account-group-actions"),
    investmentsPage: has("main.investments-page"),
    accountContainers: has("[data-testid^='account-id:']"),
    headings: has(".c11n-accordion__heading"),
    tables: has("table"),
    settlementCards: has("app-settlement-fund")
  });
})();
