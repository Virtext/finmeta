import { useState } from 'react';

/**
 * The "(i)" help bubble used next to a label or heading.
 *
 * Text always comes from the backend help registry (GET /api/help), never
 * from the frontend -- SPEC S9 §B. Rendered as plain text (help can embed
 * config values); .help-pop's white-space: pre-wrap keeps the line breaks.
 */
export default function HelpIcon({ help }: { help?: string }) {
  const [open, setOpen] = useState(false);
  if (!help) return null;
  return (
    <span className="help-icon" onClick={(e) => { e.stopPropagation(); setOpen(!open); }}>
      (i)
      {open && <span className="help-pop">{help}</span>}
    </span>
  );
}
