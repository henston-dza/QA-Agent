/** Round axis values: ``[0, step, 2 * step, …]`` with at most ``count`` steps. */
export function niceTicks(max, count = 4, whole = false) {
  if (!(max > 0)) return [0, 1]
  const rough = max / count
  const power = 10 ** Math.floor(Math.log10(rough))
  let step = [1, 2, 2.5, 5, 10].map(factor => factor * power).find(value => value >= rough)
  if (whole) step = Math.max(1, Math.ceil(step))
  const ticks = []
  for (let value = 0; value < max + step * 0.999; value += step) ticks.push(Number(value.toFixed(6)))
  return ticks
}

/** Every how many positions a label fits without touching its neighbour. */
export const labelStep = (count, width, labelWidth) => Math.max(1, Math.ceil(count / Math.max(1, Math.floor(width / labelWidth))))
