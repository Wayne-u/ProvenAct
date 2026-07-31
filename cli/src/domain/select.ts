export function selectItem<T extends {id: string}>(
  items: T[],
  query: string | undefined,
  label: (item: T) => string,
): T | undefined {
  if (!query) return items[0]
  const selected = items.find((item) => item.id === query) ?? items.find((item) => label(item) === query)
  if (!selected) throw new Error(`找不到：${query}`)
  return selected
}

export function selectContext<T extends {id: string}>(
  items: T[],
  explicit: string | undefined,
  configured: string | undefined,
  label: (item: T) => string,
): T | undefined {
  return explicit ? selectItem(items, explicit, label) : items.find((item) => item.id === configured) ?? items[0]
}
