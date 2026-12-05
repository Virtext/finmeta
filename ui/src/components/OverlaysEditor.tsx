// Overlay editing building blocks (base settings, per-element controls, format
// rules) shared by the Overlay Studio page (shell/OverlaysPage.tsx).
import { useEffect, useState } from 'react';
import { getConfig, putConfig, getDefaultFormatRules } from '../api';
import type { HelpResp } from '../types';
import HelpIcon from './HelpIcon';
import { load as yamlLoad, dump as yamlDump } from 'js-yaml';

export const ELEMENT_ORDER = [
  'imdb', 'rt_critic', 'rt_audience', 'metacritic', 'tmdb', 'letterboxd', 'trakt',
  'resolution', 'hdr', 'audio', 'network', 'status', 'trending_rank', 'ribbon',
] as const;

export const ELEMENT_LABELS: Record<string, string> = {
  imdb: 'IMDb', rt_critic: 'RT critic', rt_audience: 'RT audience',
  metacritic: 'Metacritic', tmdb: 'TMDb star rating', letterboxd: 'Letterboxd', trakt: 'Trakt',
  resolution: 'Resolution', hdr: 'HDR / Dolby Vision', audio: 'Audio codec / Atmos',
  // 2026-10-23: streaming/broadcast network from TMDb's own `networks` field
  // (e.g. "Netflix") — TV libraries only. Badge images fetched lazily from
  // Kometa-Team/Default-Images (engine.network_logos), not a flat logo pack
  // (280+ possible names, too many to pre-declare).
  network: 'Network / streaming service',
  // S9g1/K7a: TV show status from Sonarr (new season soon, returning, ended, ...) — TV libraries only.
  status: 'TV status (Sonarr)',
  // S9g2/K7b: "#<rank>" badge for items in a Trending tab list's top 10 (rank_overlay on).
  trending_rank: 'Trending rank (MDBList)',
  ribbon: 'Ribbon text',
};

// "status"/"network" only ever do anything for TV libraries (TV status from
// Sonarr; TMDb's `networks` field doesn't exist for movies).
export const TV_ONLY_KEYS = new Set(['status', 'network']);
const GRID_ROWS: (string[])[] = [
  ['top_left','top_center','top_right'],
  ['center_left','center','center_right'],
  ['bottom_left','bottom_center','bottom_right'],
];
const ALL_POSITIONS = GRID_ROWS.flat();

export interface DocElementState {
  enabled?: boolean;
  position?: string | null;   // ''/null => follow base anchor
  x_offset?: number; y_offset?: number; size?: number | null;
  color?: string; back_color?: string; radius?: number | null;
  padding_x?: number; padding_y?: number; opacity?: number;
  group?: string; weight?: number;
  full_width?: boolean;   // "status"/"trending_rank" only — see ElementControls
}
export interface OverlayDoc {
  base_position: string; margin: number; font_size: number; bg: string; fg: string;
  radius: number; ribbon_text?: string | null; elements: Record<string, DocElementState>;
  status_colors?: Record<string, string>;
}

// TV status (Sonarr) ribbon colours (engine.tv_status.STATUS_COLORS), fine-tunable
// per status value via overlays.style.status_colors -- shown 6-digit (no alpha) for
// a plain colour swatch; backend accepts either #RRGGBB or #RRGGBBAA.
const STATUS_COLOR_KEYS: {key:string; label:string; builtin:string}[] = [
  {key:'new_series', label:'New series', builtin:'#16A34A'},
  {key:'new_season_soon', label:'New season soon', builtin:'#0D9488'},
  {key:'new_season_started', label:'New season started', builtin:'#2563EB'},
  {key:'upcoming_episode', label:'Upcoming episode', builtin:'#4F46E5'},
  {key:'upcoming_finale', label:'Upcoming finale', builtin:'#D97706'},
  {key:'season_finale_aired', label:'Season finale aired', builtin:'#EA580C'},
  {key:'final_episode_aired', label:'Final episode aired', builtin:'#DC2626'},
  {key:'returning', label:'Returning', builtin:'#0891B2'},
  {key:'ended', label:'Ended', builtin:'#475569'},
  {key:'canceled', label:'Canceled', builtin:'#991B1B'},
];


// ---------------------------------------------------------------------------
// BaseSettings, ElementControls and FormatRulesSection (further below)
// exported 2026-11-09 for reuse in the modern shell's OverlaysPage.tsx --
// operator-requested feature parity before Settings' own Overlays tab can
// be hidden there (same redundancy-removal reasoning as Packs/Profiles/
// Automation). Reused as-is, not duplicated -- these three components are
// already correct and already exercised by the classic Overlays tab.
export function BaseSettings({doc, patchBase}:{doc:OverlayDoc; patchBase:(k:keyof OverlayDoc,v:any)=>void}) {
  return (
    <fieldset className="overlay-fieldset">
      <legend>Base settings</legend>
      <div className="field-grid-3col">
        <label className="form-label">Anchor
          <select value={doc.base_position} onChange={(e)=>patchBase('base_position', e.target.value)}>
            {ALL_POSITIONS.map(p=><option key={p} value={p}>{p.replace('_',' ')}</option>)}
          </select>
        </label>
        <NumField label="Margin (px)" value={doc.margin} min={0} max={500} onCommit={(v)=>patchBase('margin',v)}/>
        <NumField label="Font size" value={doc.font_size} min={8} max={300} onCommit={(v)=>patchBase('font_size',v)}/>
        <ColorField label="Backdrop" value={doc.bg} allowAlpha onChange={(v)=>patchBase('bg',v)}/>
        <ColorField label="Text color" value={doc.fg} allowAlpha={false} onChange={(v)=>patchBase('fg',v)}/>
        <NumField label="Radius" value={doc.radius} min={0} max={100} onCommit={(v)=>patchBase('radius',v)}/>
      </div>
    </fieldset>
  );
}

// ---------------------------------------------------------------------------
// KometaLogoRow, NewPackForm, InstalledPacksSection, PackNamingHelp and their
// supporting tables moved to PacksPanel.tsx 2026-11-09 (S14) -- see that
// file's header comment for why.
// ---------------------------------------------------------------------------

export function ElementControls({doc, updateElement, setRibbonText, updateStatusColor, collectionType,
                          dateStyle, onDateStyleChange, dateStyleErr, hidePositionControls}:{
  doc:OverlayDoc; updateElement:(k:string,p:any)=>void; setRibbonText:(v:string|null)=>void;
  updateStatusColor:(statusKey:string, color:string|null)=>void;
  collectionType?: string | null;
  dateStyle: string; onDateStyleChange: (v: string) => void; dateStyleErr: string | null;
  /** The modern Overlay Studio page (OverlaysPage.tsx) has a live draggable
   * canvas that already covers position (NineGrid) and size -- passing this
   * true there hides those three controls so there's one obvious place to
   * set them, not two that can silently disagree. Classic callers never
   * pass it (undefined = false), so the Settings ▸ Overlays tab is
   * unaffected -- it has no canvas, so these remain its only way in. */
  hidePositionControls?: boolean;
}) {
  const [openKey, setOpenKey] = useState<string|''>('imdb');
  // Hide elements that can never do anything for this library's type (e.g.
  // "TV status (Sonarr)" on a movies library) instead of showing a dead toggle.
  const visible = ELEMENT_ORDER.filter((key) => {
    if (!TV_ONLY_KEYS.has(key)) return true;
    return !collectionType || collectionType === 'tvshows';
  });
  return (
    <fieldset className="overlay-fieldset">
      <legend>Elements</legend>
      {visible.map((key) => {
        const e = doc.elements[key] ?? {};
        const enabled = e.enabled !== false;
        const isOpen = openKey===key;
        return (
          <div key={key} className={`element-row ${enabled?'':'disabled'}`}
               onClick={()=>setOpenKey(isOpen ? '' : key)} role="button" aria-expanded={isOpen}>
            <span className="element-toggle-label">
              <input type="checkbox" checked={!!e.enabled} onClick={(ev)=>ev.stopPropagation()}
                     onChange={(ev)=>updateElement(key,{enabled:ev.target.checked})}/>
              <span>{ELEMENT_LABELS[key]}</span>
            </span>
            <span className="element-expand-btn" aria-hidden="true">
              {isOpen?'▼':'▸'}
            </span>
            {isOpen && (
              <div className="element-controls-grid" onClick={(ev)=>ev.stopPropagation()}>
                {!hidePositionControls && (
                  <>
                    <NineGrid current={e.position || null} basePosition={doc.base_position} onSelect={(pos)=>updateElement(key,{position:pos})}/>

                    <NumField label="X offset" value={e.x_offset??0} min={-1500} max={1500} onCommit={(v)=>updateElement(key,{x_offset:v})}/>
                    <NumField label="Y offset" value={e.y_offset??0} min={-1500} max={1500} onCommit={(v)=>updateElement(key,{y_offset:v})}/>
                    <SizeInput value={e.size ?? null} placeholder={`inherit (${doc.font_size}px)`}
                               onCommit={(v)=>updateElement(key,{size:v===null? null : Math.max(8,Math.min(240,v))})}/>
                  </>
                )}
                <ColorField label="Text color" value={e.color??''} allowAlpha onChange={(v)=>updateElement(key,{color:v||undefined})}/>
                <ColorField label="Backdrop" value={e.back_color??''} allowAlpha onChange={(v)=>updateElement(key,{back_color:v||undefined})}/>
                <NullableNumField label="Radius (px)" value={e.radius ?? ''} min={0} max={100}
                                  emptyLabel="(inherit)" onCommit={(v)=>updateElement(key,{radius: v===null? null : v})}/>
                <NumField label="Pad X" value={e.padding_x??10} min={0} max={60} onCommit={(v)=>updateElement(key,{padding_x:v})}/>
                <NumField label="Pad Y" value={e.padding_y??6} min={0} max={60} onCommit={(v)=>updateElement(key,{padding_y:v})}/>
                <RangeSlider label="Opacity" value={e.opacity??1.0} step={0.05} onChange={(v)=>updateElement(key,{opacity:v})}/>

                {(key==='status' || key==='trending_rank') && (
                  <label className="full-width-toggle">
                    <input type="checkbox" checked={e.full_width ?? key === 'status'}
                           onChange={(ev)=>updateElement(key,{full_width:ev.target.checked})}/>
                    <span>Full-width bar <span className="field-hint muted">(uncheck for a pill sized to the text, using Pad X/Y above)</span></span>
                  </label>
                )}

                {key==='ribbon' && (
                  <label className="form-label overlay-ribbon-text">Ribbon text
                    <input type="text" maxLength={120} value={doc.ribbon_text ?? ''} placeholder="(empty = no ribbon)"
                           onChange={(ev)=>setRibbonText(ev.target.value || null)}/>
                  </label>
                )}

                {key==='status' && (
                  <label className="form-label" style={{gridColumn:'span 2'}}>
                    Date style <span className="field-hint muted">(applies everywhere this element is used, not just this profile)</span>
                    <select value={dateStyle} onChange={(ev)=>onDateStyleChange(ev.target.value)}>
                      <option value="relative">relative (TODAY / TOMORROW / weekday / DD.MM)</option>
                      <option value="classic">classic (always DD.MM)</option>
                      <option value="weekday">weekday (always a day name, never a date)</option>
                    </select>
                    {dateStyleErr && <span className="error">{dateStyleErr}</span>}
                  </label>
                )}

                {key==='status' && (
                  <div className="overlay-status-colors" style={{gridColumn:'1 / -1'}}>
                    <p className="form-label" style={{marginBottom:'4px'}}>
                      Per-status ribbon colour (overrides "Backdrop" above for that one status; empty = built-in default)
                    </p>
                    <div className="element-controls-grid">
                      {STATUS_COLOR_KEYS.map(({key:sk, label, builtin}) => (
                        <ColorField key={sk} label={`${label} (default ${builtin})`}
                                    value={(doc.status_colors||{})[sk] ?? ''}
                                    allowAlpha={false}
                                    onChange={(v)=>updateStatusColor(sk, v || null)}/>
                      ))}
                    </div>
                  </div>
                )}
              </div>
            )}
          </div>
        );
      })}
    </fieldset>
  );
}

// ---------------------------------------------------------------------------
function NineGrid({current, basePosition, onSelect}:{current:string|null; basePosition:string; onSelect:(pos:string)=>void}) {
  const effective = current ?? basePosition;
  return (
    <div className="nine-grid" role="group" aria-label="Position grid">
      {GRID_ROWS.map((row,r) => row.map((col,c) => (
        <button key={col} type="button"
                className={`nine-cell ${effective===col?'active':''}`}
                title={`${r+1}-${c+1} (${col.replace('_',' ')})`}
                onClick={()=>onSelect(col)}></button>
      )))}
    </div>
  );
}

// ---------------------------------------------------------------------------
// ---------------------------------------------------------------------------
// Format rules (K9): read-only rule list per category with enabled toggle +
// priority editing, saved via the existing config API (overlays.format_rules,
// validated server-side). For the previewed item, shows which rule matched per
// category (from the plan entry) or "no match". Help text comes from /api/help.
interface FormatRuleEntry { key: string; match: string; label: string; image: string; priority: number; enabled: boolean }
const FORMAT_CATEGORIES = [
  { id: 'resolution', title: 'Resolution' },
  { id: 'dynamic_range', title: 'Dynamic range (HDR)' },
  { id: 'audio', title: 'Audio' },
] as const;

export function FormatRulesSection({ helpResp, selectedIds, previews }: {
  helpResp: HelpResp | null;
  selectedIds: string[];
  previews: { item_id: string; format_rule_matches?: Record<string, { key: string; label: string } | null> }[];
}) {
  const [rules, setRules] = useState<Record<string, FormatRuleEntry[]>>({});
  const [saveMsg, setSaveMsg] = useState<string | null>(null);
  const [saveErr, setSaveErr] = useState<string | null>(null);

  useEffect(() => {
    // Defaults come from the backend endpoint (S9d1) so the UI never drifts
    // from DEFAULT_FORMAT_RULES; stored rules win per category.
    Promise.all([getConfig(), getDefaultFormatRules()]).then(([d, dr]) => {
      const fr = (d.parsed?.overlays?.format_rules as Record<string, FormatRuleEntry[]>) || {};
      setRules(normalizeFormatRules(dr.rules, fr));
    }).catch(() => {});
  }, []);

  function patchRule(cat: string, idx: number, patch: Partial<FormatRuleEntry>) {
    setRules(prev => ({ ...prev, [cat]: prev[cat].map((r, i) => (i === idx ? { ...r, ...patch } : r)) }));
  }

  async function save() {
    setSaveErr(null); setSaveMsg(null);
    try {
      const d = await getConfig();
      let docYaml: any;
      try { docYaml = (yamlLoad(d.yaml) as any) ?? {}; } catch { docYaml = {}; }
      if (!docYaml.overlays || typeof docYaml.overlays !== 'object') docYaml.overlays = {};
      // Persist rules in the stored categories' order; keep other overlays keys intact.
      const ordered: Record<string, FormatRuleEntry[]> = {};
      for (const cat of Object.keys(rules)) {
        ordered[cat] = [...rules[cat]].sort((a, b) => a.priority - b.priority);
      }
      docYaml.overlays.format_rules = ordered;
      await putConfig(yamlDump(docYaml, { noRefs: true, lineWidth: -1 }));
      setSaveMsg('Format rules saved');
      setTimeout(() => setSaveMsg(null), 3500);
    } catch (e: any) {
      setSaveErr(e?.message ?? 'save failed');
    }
  }

  const helpFor = helpResp?.help['overlays.format_rules']?.long;
  // Which rule matched per category for the FIRST selected preview item.
  const firstPreview = selectedIds.length ? previews.find(p => p.item_id === selectedIds[0]) : undefined;

  return (
    <fieldset className="overlay-fieldset format-rules-section">
      <legend>Format rules {helpFor && <HelpIcon help={helpFor}/>}</legend>
      {Object.keys(rules).length === 0 ? (
        <div className="field-hint muted">Loading rules…</div>
      ) : (
        <>
          {FORMAT_CATEGORIES.map(({ id, title }) => {
            const list = rules[id] ?? [];
            const matched = firstPreview?.format_rule_matches?.[id];
            return (
              <div key={id} className="format-rules-category" style={{ marginBottom: '10px' }}>
                <div className="format-rules-cat-head">
                  <strong>{title}</strong>
                  <span className="field-hint muted">
                    {matched ? `matched: ${matched.key} (${matched.label})` : 'no match'}
                  </span>
                </div>
                <table className="format-rules-table">
                  <thead><tr><th>Enabled</th><th>Rule</th><th>Conditions</th><th>Priority</th></tr></thead>
                  <tbody>
                    {list.map((r, i) => (
                      <tr key={r.key} className={matched?.key === r.key ? 'matched' : ''}>
                        <td><input type="checkbox" checked={!!r.enabled} onChange={(e) => patchRule(id, i, { enabled: e.target.checked })}/></td>
                        <td>{r.label} <span className="field-hint muted">({r.key})</span></td>
                        <td><code>{r.match}</code></td>
                        <td><input type="number" min={0} value={r.priority}
                                   onChange={(e) => patchRule(id, i, { priority: Math.max(0, parseInt(e.target.value || '0', 10)) })}/></td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            );
          })}
          <div style={{ display: 'flex', gap: '10px', alignItems: 'center' }}>
            <button type="button" className="btn primary" onClick={() => void save()}>Save format rules</button>
            {saveMsg && <span className="field-msg ok">{saveMsg}</span>}
            {saveErr && <span className="error">{saveErr}</span>}
          </div>
        </>
      )}
    </fieldset>
  );
}

function normalizeFormatRules(
  defaults: Record<string, FormatRuleEntry[]>,
  stored: Record<string, FormatRuleEntry[]>): Record<string, FormatRuleEntry[]> {
  // Backend defaults (fetched from /api/format-rules/defaults) are the single
  // source of truth; stored rules (if any) win per category.
  const out: Record<string, FormatRuleEntry[]> = {};
  for (const cat of Object.keys(defaults)) {
    const s = stored[cat];
    out[cat] = (s && s.length ? s : defaults[cat]).map(r => ({ ...r }));
  }
  return out;
}



// ---- small reusable form widgets ------------------------------------------
function NumField({label,value,min,max,onCommit}:{
  label:string; value:number|null|undefined; min?:number; max?:number; onCommit:(v:number)=>void;
}) {
  const [draft,setDraft] = useState<string>(value==null?'':String(value));
  useEffect(()=>{ setDraft(value==null?'':String(value)); },[value]);
  return (
    <label className="form-label num-field" title={`${min??'−?–'}${max!=null?`–${max}px`:''}`}>
      {label}
      <input type="number" step={1} value={draft} disabled={value==null}
             onChange={(e)=>setDraft(e.target.value)}
             onBlur={()=>{ if(draft.trim()==='') return; let n=Number(draft); if(Number.isNaN(n)) return;
               if(min!=null)n=Math.max(min,n); if(max!=null)n=Math.min(max,n); onCommit(Math.round(n)); }}/>
    </label>
  );
}

function NullableNumField({label,value,min,max,emptyLabel,onCommit}:{
  label:string; value:number|string|null|undefined; min?:number; max?:number; emptyLabel?:string; onCommit:(v:any)=>void;
}) {
  const isNull = value===null || value==='' ;
  const [draft,setDraft] = useState<string>(isNull?'':String(value ?? ''));
  useEffect(()=>{ setDraft(isNull?'':String(value ?? '')); },[value]); // eslint-disable-line react-hooks/exhaustive-deps
  function commit() {
    if (draft.trim()==='') { onCommit(null); return; }
    const n = parseInt(String(draft),10);
    if (Number.isNaN(n)) { onCommit(null); return; }
    let v = n;
    if (min != null) v = Math.max(min, v);
    if (max != null) v = Math.min(max, v);
    onCommit(Math.round(v));
  }
  return (
    <label className="form-label num-field">
      {label}
      <input type="text" inputMode="numeric" value={draft} placeholder={emptyLabel ?? '(inherit)'} spellCheck={false}
             onChange={(e)=>setDraft(e.target.value)} onBlur={()=>commit()}/>
    </label>
  );
}

function SizeInput({value,placeholder,onCommit}:{value:number|null; placeholder:string; onCommit:(v:number|null)=>void}) {
  const [draft,setDraft]=useState<string>(value==null?'':String(value));
  useEffect(()=>{ setDraft(value==null?'':String(value)); },[value]);
  return (
    <label className="form-label">Size (px)
      <input type="text" inputMode="numeric" value={draft} placeholder={placeholder} spellCheck={false}
             onChange={(e)=>setDraft(e.target.value)}
             onBlur={()=>{ if(!draft.trim()){onCommit(null);return;} const n=parseInt(draft,10); if(Number.isNaN(n)) onCommit(null); else onCommit(n); }}/>
    </label>
  );
}

const HEX6 = /^#[0-9A-Fa-f]{6}$/;
const HEX8 = /^#[0-9A-Fa-f]{8}$/;
function normalizeHex(raw: string): string {
  let s = raw.trim();
  if (!s) return '';
  if (s[0] !== '#' && /^[0-9A-Fa-f]{6}$/.test(s)) s = '#'+s;
  if (HEX6.test(s) || HEX8.test(s)) return s.toUpperCase();
  return raw; // leave invalid input visible until it becomes valid again
}

function ColorField({label,value,allowAlpha,onChange}:{label:string; value?:string|undefined; allowAlpha:boolean; onChange:(v:string)=>void}) {
  const full = value ?? '';
  const sixDigitForPicker = HEX8.test(full)? full.slice(0,7) : (full ? full : '#ffffff');
  return (
    <label className="form-label color-field" title={allowAlpha? 'Hex #RRGGBB or #RRGGBBAA' : 'Hex #RRGGBB'}>
      {label}
      <div style={{display:'flex',gap:'6px'}}>
        <input type="color" value={sixDigitForPicker} disabled={!allowAlpha&&false} aria-hidden={!allowAlpha} tabIndex={!allowAlpha?-1:0}
               onChange={(e)=>{
                 const hex6 = e.target.value;
                 if (!allowAlpha) { onChange(hex6); }
                 else {
                   const m = full.match(/^#([0-9A-Fa-f]{6})([0-9A-Fa-f]{2})$/i);
                   onChange('#'+hex6.replace('#','')+(m && m[2] ? m[2].toUpperCase() : 'FF'));
                 }
               }}/>
        <input type="text" value={full} placeholder="(inherit)" spellCheck={false}
               onChange={(e)=>onChange(normalizeHex(e.target.value))}/>
      </div>
    </label>
  );
}

function RangeSlider({label,value,step,onChange}:{label:string;value:number;step:number;onChange:(v:number)=>void}) {
  return (
    <label className="form-label range-field">
      {label}: {Math.round(value*100)}%
      <input type="range" min={0} max={1} step={step} value={value} onChange={(e)=>onChange(Number(e.target.value))}/>
    </label>
  );
}
