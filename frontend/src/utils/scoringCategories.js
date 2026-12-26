import { slugify } from './slug.js'

function uniqueIds(categories) {
  const seen = new Set()
  return categories.map((category) => {
    if (!category.id) return category
    let id = category.id
    for (let n = 2; seen.has(id); n += 1) id = `${category.id}_${n}`
    seen.add(id)
    return id === category.id ? category : { ...category, id }
  })
}

// The id is hidden in the form, so it always follows the label.
export function relabelCategory(categories, index, label) {
  const next = [...categories]
  next[index] = { ...next[index], id: slugify(label) || `category_${index + 1}`, label }
  return uniqueIds(next)
}

// The API rejects an empty list: no categories means leaving the field out.
export function toRequestConfig(config) {
  const { scoring_categories: categories, ...rest } = config
  return categories?.length ? config : rest
}

// An older backend sends no category list, so fall back to the score keys.
export function scorecardColumns(categories, scorecard) {
  if (categories?.length) return categories
  return Object.keys(scorecard[0]?.vectors ?? {}).map((id) => ({ id, label: id }))
}
