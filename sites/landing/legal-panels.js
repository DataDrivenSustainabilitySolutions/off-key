let previousScrollY = window.scrollY;

window.addEventListener("scroll", () => {
  const scrollingUp = window.scrollY < previousScrollY;
  previousScrollY = window.scrollY;
  if (!scrollingUp || !location.hash) return;

  const panel = document.querySelector(".legal-panel:target:not([hidden])");
  if (panel && panel.getBoundingClientRect().top >= window.innerHeight) {
    panel.hidden = true;
    history.replaceState(history.state, "", location.pathname + location.search);
  }
}, { passive: true });

window.addEventListener("hashchange", () => {
  const panel = document.querySelector(".legal-panel:target[hidden]");
  if (panel) {
    panel.hidden = false;
    panel.focus({ preventScroll: true });
    panel.scrollIntoView();
  }
});
