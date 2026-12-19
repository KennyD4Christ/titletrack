/** Jump links for the long dashboard. They scroll the page and move focus; they do not touch the URL or the router, so they
 *  cannot interfere with navigation. */
export default function SectionNav({ items }) {
  const go = (id) => {
    const el = document.getElementById(id);
    if (!el) return;
    const reduce = typeof window.matchMedia === "function" && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    if (typeof el.scrollIntoView === "function") el.scrollIntoView({ behavior: reduce ? "auto" : "smooth", block: "start" });
    if (typeof el.focus === "function") el.focus({ preventScroll: true });
  };
  return (
    <nav className="dash-nav" aria-label="Dashboard sections">
      <ul>
        {items.map((item) => (
          <li key={item.id}>
            <button type="button" className="dash-nav-btn" onClick={() => go(item.id)}>{item.label}</button>
          </li>
        ))}
      </ul>
    </nav>
  );
}
