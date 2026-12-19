import { toNumber } from "../../utils/format.js";

const whole = new Intl.NumberFormat("en-NG", { style: "currency", currency: "NGN", minimumFractionDigits: 0, maximumFractionDigits: 0 });
const withKobo = new Intl.NumberFormat("en-NG", { style: "currency", currency: "NGN", minimumFractionDigits: 2, maximumFractionDigits: 2 });

/** The exact amount, in full: ₦2,161,920,000. A whole-naira amount shows no decimals (so it reads the same as the headline
 *  figure); an amount with kobo keeps them (₦1,250.50) instead of being rounded. Never abbreviated (no bn / m). */
export function dashMoney(value) {
  const n = toNumber(value);
  return Number.isInteger(n) ? whole.format(n) : withKobo.format(n);
}

/** What fraction of `whole` is `part`, as a CSS width in percent (0 to 100). Used only to draw bars: it is never shown as a figure. */
export function share(part, whole) {
  const p = toNumber(part);
  const w = toNumber(whole);
  if (!(w > 0) || !(p > 0)) return 0;
  return Math.min(100, (p / w) * 100);
}
