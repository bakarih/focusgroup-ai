import { scorecardColumns } from '../../utils/scoringCategories.js'

export function ScorecardTable({ scorecard, categories, personas }) {
  const sorted = [...scorecard].sort((a, b) => b.composite_score - a.composite_score)
  const columns = scorecardColumns(categories, scorecard)
  const personaLabel = (id) => personas.find((p) => p.id === id)?.name || id

  return (
    <table className="scorecard-table">
      <thead>
        <tr>
          <th>Option</th>
          {columns.map((category) => (
            <th key={category.id} title={category.description}>
              {category.label}
            </th>
          ))}
          {personas.map((p) => (
            <th key={p.id}>{personaLabel(p.id)}</th>
          ))}
          <th>Composite</th>
        </tr>
      </thead>
      <tbody>
        {sorted.map((entry) => (
          <tr key={entry.candidate_name}>
            <td>{entry.candidate_name}</td>
            {columns.map((category) => (
              <td key={category.id}>{entry.vectors[category.id]}</td>
            ))}
            {personas.map((p) => (
              <td key={p.id}>{entry.persona_ratings[p.id]}</td>
            ))}
            <td>
              <strong>{entry.composite_score}</strong>
            </td>
          </tr>
        ))}
      </tbody>
    </table>
  )
}
