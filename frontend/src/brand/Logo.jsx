/**
 * The HINSHO logo as React components. The geometry equals ``qa_agent/core/brand.py``.
 * Pillars and wordmark use the current text colour, the path uses the accent of the theme.
 */
export const PRODUCT_NAME = 'HINSHO'
export const PRODUCT_DESCRIPTION = 'Autonomous AI Software Testing Platform'
export const TAGLINE = 'Autonomous Intelligence. Adaptive Testing.'

const MARK_PILLARS = 'M6 12.5h8.5V42H6z M33.5 6H42v29.5h-8.5z'
const MARK_PATH = 'M13.5 25.75H16.95L27.95 14.75H34.5V22.25H31.05L20.05 33.25H13.5z'
const WORDMARK_SOLID = 'M0 0h5v11.5h12.5V0h5v28h-5V16.5H5V28H0z M30.5 0h5v28h-5z M43.5 0h5.6L62 19.8V0h5v28h-5.6L48.5 8.2V28h-5z M103.5 0h5v11.5H121V0h5v28h-5V16.5h-12.5V28h-5z'
const WORDMARK_LINE = 'M93.1 8.3A5.9 5.9 0 0 0 87.2 2.5H82.3A5.75 5.75 0 0 0 82.3 14H88A5.75 5.75 0 0 1 88 25.5H82.5A5.9 5.9 0 0 1 76.6 19.7 M146 2.5a10.5 10.5 0 0 1 10.5 10.5v2a10.5 10.5 0 0 1-21 0v-2A10.5 10.5 0 0 1 146 2.5z'

/** The compact symbol. ``mono`` draws it in one colour. */
export function Mark({ size = 28, mono = false, title }) {
  return (
    <svg width={size} height={size} viewBox="0 0 48 48" role={title ? 'img' : undefined} aria-label={title} aria-hidden={title ? undefined : 'true'} focusable="false">
      <path d={MARK_PATH} fill={mono ? 'currentColor' : 'var(--accent-mark)'} className="mark-path" />
      <path d={MARK_PILLARS} fill="currentColor" />
    </svg>
  )
}

/** Symbol and wordmark. */
export function Logo({ height = 22, title = PRODUCT_NAME }) {
  return (
    <svg width={(height * 186) / 36} height={height} viewBox="0 0 186 36" role="img" aria-label={title} focusable="false">
      <g transform="translate(-6 -6)">
        <path d={MARK_PATH} fill="var(--accent-mark)" className="mark-path" />
        <path d={MARK_PILLARS} fill="currentColor" />
      </g>
      <g transform="translate(49.5 6) scale(.857)">
        <path d={WORDMARK_SOLID} fill="currentColor" />
        <path d={WORDMARK_LINE} fill="none" stroke="currentColor" strokeWidth="5" />
      </g>
    </svg>
  )
}
