import { share } from "./dashFormat.js";

/** One horizontal bar made of coloured parts. Decorative: the same counts are always written out beside it, so it is hidden
 *  from assistive technology. Each part is drawn as its count out of `total`; if the parts do not add up to the total, the
 *  rest of the bar stays empty rather than being stretched. */
export default function SegmentedBar({ segments, total }) {
  return (
    <span className="dash-seg" aria-hidden="true">
      {segments.filter((s) => s.value > 0).map((s) => (
        <span key={s.key} className={`dash-seg-part tone-${s.tone}`} style={{ width: `${share(s.value, total)}%` }} />
      ))}
    </span>
  );
}
