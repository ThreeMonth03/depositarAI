/** Write a number with its unit, such as "30 minutes" or "30 分鐘". */
export function inUnit(locale: string, amount: number, unit: string): string {
  return new Intl.NumberFormat(locale, {
    style: "unit",
    unit,
    unitDisplay: "long",
  }).format(amount);
}
