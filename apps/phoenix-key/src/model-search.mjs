// Search only pinned catalog entries. Descriptive facts are not hardware detection.
export function searchModels(models, facts, query) {
  const byId = new Map(facts.map(f => [f.model, f]));
  const tokens = query.trim().toLowerCase().split(/\s+/).filter(Boolean);
  return models.map(id => {
    const f = byId.get(id);
    const label = f?.name ? id + " — " + f.name : id;
    const haystack = [id, f?.name, f?.cpu_generation, ...(f?.stock_gpu ?? [])].filter(Boolean).join(" ").toLowerCase();
    return { id, label, haystack };
  }).filter(m => tokens.every(t => m.haystack.includes(t))).map(({id,label}) => ({id,label}));
}
