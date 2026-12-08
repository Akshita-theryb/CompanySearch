import { useEffect, useState } from "react";
import { getJSON, postJSON, type FormInfo, type RunState } from "../api";

const LABELS: Record<string, string> = {
  industry_type: "Industry",
  products: "Products / services",
  country: "Country",
  state: "State / region",
  city: "City",
  areas: "Areas / industrial zones",
  target: "Target (new companies)",
  business_type: "Business type",
  contact_roles: "Contact roles",
  exclude: "Exclude",
};

/** Same rules as questionnaire.validate(): required fields, target a whole number 1..max. */
function validate(info: FormInfo, values: Record<string, string>) {
  const errors: Record<string, string> = {};
  for (const q of info.questions) {
    const v = (values[q.name] ?? "").trim();
    if (q.name === "target") {
      if (!/^\d+$/.test(v) || +v < 1 || +v > info.max_target)
        errors.target = `Please enter a number between 1 and ${info.max_target}.`;
    } else if (q.required && !v) errors[q.name] = "This one is required, please enter a value.";
  }
  return errors;
}

export function SearchForm({ active, onStarted }: { active: RunState | null; onStarted: (id: string) => void }) {
  const [info, setInfo] = useState<FormInfo | null>(null);
  const [values, setValues] = useState<Record<string, string>>({});
  const [errors, setErrors] = useState<Record<string, string>>({});
  const [busy, setBusy] = useState(false);
  const [refused, setRefused] = useState<string | null>(null);

  useEffect(() => {
    getJSON<FormInfo>("/api/form").then(setInfo);
  }, []);

  if (!info) return <p className="muted">Loading…</p>;
  const running = active && (active.status === "running" || active.status === "queued") ? active : null;

  async function submit(ev: React.FormEvent) {
    ev.preventDefault();
    const errs = validate(info!, values);
    setErrors(errs);
    setRefused(null);
    if (Object.keys(errs).length) return;
    setBusy(true);
    try {
      const r = await postJSON("/api/runs", values);
      if (r.status === 201) onStarted(r.data.run_id);
      else if (r.status === 409) setRefused(r.data.active_run_id);
      else if (r.status === 422) setErrors(r.data.errors ?? {});
      else setErrors({ _: `Server error ${r.status}` });
    } finally {
      setBusy(false);
    }
  }

  return (
    <form className="search-form" onSubmit={submit} noValidate>
      <h2>New search</h2>
      {running && (
        <div className="notice">
          A search is running (<a href={`#/run/${running.run_id}`}>{running.run_id}</a>). Only one search can
          run at a time, so starting another is <b>refused</b> until it finishes or you stop it.
        </div>
      )}
      {refused && (
        <div className="notice error">
          Refused: search <a href={`#/run/${refused}`}>{refused}</a> is already running.
        </div>
      )}
      {errors._ && <div className="notice error">{errors._}</div>}
      {info.questions.map((q) => (
        <label key={q.name} className={errors[q.name] ? "field invalid" : "field"}>
          <span className="label">
            {LABELS[q.name] ?? q.name}
            {q.required ? <span className="req"> *</span> : <span className="muted"> (optional)</span>}
          </span>
          <input
            name={q.name}
            inputMode={q.name === "target" ? "numeric" : undefined}
            value={values[q.name] ?? ""}
            placeholder={`e.g. ${q.examples.join(" | ")}`}
            title={q.question}
            onChange={(e) => setValues({ ...values, [q.name]: e.target.value })}
          />
          <span className="hint">{errors[q.name] ?? q.question}</span>
        </label>
      ))}
      <button type="submit" className="primary" disabled={busy || !!running}>
        {busy ? "Starting…" : "Start search"}
      </button>
      <p className="muted small">
        Model {info.model ?? "(OLLAMA_MODEL not set)"} · up to {info.max_rounds} rounds × {info.max_cycles} cycles
      </p>
    </form>
  );
}
