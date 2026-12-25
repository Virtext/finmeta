// The rule fields a collection and a playlist share (`filter:` in config.yml).
export interface Rules {
  year_from: string; year_to: string; min_rating: string;
  genres: string; studios: string; networks: string; actors: string; directors: string;
}

export const NO_RULES: Rules = {
  year_from: '', year_to: '', min_rating: '',
  genres: '', studios: '', networks: '', actors: '', directors: '',
};
const NUMBERS = ['year_from', 'year_to', 'min_rating'];
const KEYS = Object.keys(NO_RULES) as (keyof Rules)[];

export const split = (s: string) => s.split(',').map((x) => x.trim()).filter(Boolean);

export function rulesFromDoc(filter: any): Rules {
  const out = { ...NO_RULES };
  for (const k of KEYS) {
    const v = filter?.[k];
    out[k] = Array.isArray(v) ? v.join(', ') : v?.toString() ?? '';
  }
  return out;
}

export function rulesToDoc(rules: Rules): Record<string, number | string[]> {
  const out: Record<string, number | string[]> = {};
  for (const k of KEYS) {
    if (!split(rules[k]).length) continue;
    out[k] = NUMBERS.includes(k) ? Number(rules[k]) : split(rules[k]);
  }
  return out;
}

export function RuleInputs({ rules, disabled, tv, onChange }: {
  rules: Rules; disabled: boolean; tv: boolean; onChange: (patch: Partial<Rules>) => void;
}) {
  const field = (key: keyof Rules, label: string, props: Record<string, unknown> = {}) => (
    <input className="config-input" type="text" aria-label={label} placeholder={label} title={label}
           disabled={disabled} value={rules[key]}
           onChange={(e) => onChange({ [key]: e.target.value })} {...props} />
  );
  const small = { type: 'number', style: { width: 95 } };
  return (
    <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap' }}>
      {field('year_from', 'Year from', small)}
      {field('year_to', 'Year to', small)}
      {field('min_rating', 'Min rating', { ...small, step: 0.1, min: 0, max: 10 })}
      {field('genres', 'Genres, e.g. Horror, Thriller')}
      {field('studios', 'Studios, e.g. Pixar')}
      {(tv || rules.networks) && field('networks', 'Networks, e.g. HBO, Netflix')}
      {field('actors', 'Actors')}
      {field('directors', tv ? 'Directors or creators' : 'Directors')}
    </div>
  );
}
