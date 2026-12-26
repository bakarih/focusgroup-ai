import { relabelCategory } from '../../utils/scoringCategories.js'

const MAX_CATEGORIES = 6

export function ScoringCategoryListEditor({ categories, onChange }) {
  const canAdd = categories.length < MAX_CATEGORIES

  function updateDescription(index, description) {
    const next = [...categories]
    next[index] = { ...next[index], description }
    onChange(next)
  }

  function addCategory() {
    if (canAdd) onChange([...categories, { id: '', label: '', description: '' }])
  }

  function removeCategory(index) {
    onChange(categories.filter((_, i) => i !== index))
  }

  return (
    <fieldset className="list-editor">
      <legend>
        Scoring categories ({categories.length} of {MAX_CATEGORIES})
      </legend>
      {categories.length === 0 && (
        <p className="normalized-summary">The default four categories are used.</p>
      )}
      {categories.map((category, index) => (
        <div className="list-editor-row category-row" key={index}>
          <input
            type="text"
            placeholder="Category label"
            value={category.label}
            onChange={(e) => onChange(relabelCategory(categories, index, e.target.value))}
            required
          />
          <input
            type="text"
            placeholder="What a 10 means"
            value={category.description}
            onChange={(e) => updateDescription(index, e.target.value)}
            required
          />
          <button type="button" onClick={() => removeCategory(index)}>
            Remove
          </button>
        </div>
      ))}
      <button type="button" onClick={addCategory} disabled={!canAdd}>
        + Add category
      </button>
    </fieldset>
  )
}
