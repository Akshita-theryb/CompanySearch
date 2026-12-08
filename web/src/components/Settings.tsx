import { useEffect, useState } from "react";
import { getJSON, postJSON, sendJSON, type RunState, type SettingField, type SettingsResponse } from "../api";

type Values = Record<string, string>;
type OllamaCheck = { ok: boolean; models?: string[]; error?: string } | null;

/** Values shown in the inputs: saved values, and empty boxes for API keys (empty = keep the saved key). */
function initialValues(s: SettingsResponse): Values {
  const v: Values = {};
  for (const g of s.groups) for (const f of g.fields) v[f.key] = f.type === "secret" ? "" : f.value ?? "";
  return v;
}

export function Settings({ active }: { active: RunState | null }) {
  const [data, setData] = useState<SettingsResponse | null>(null);
  const [values, setValues] = useState<Values>({});
  const [saved, setSaved] = useState<Values>({});
  const [errors, setErrors] = useState<Record<string, string>>({});
  const [notice, setNotice] = useState<{ kind: "ok" | "error"; text: string } | null>(null);
  const [busy, setBusy] = useState(false);
  const [check, setCheck] = useState<OllamaCheck>(null);
  const [checking, setChecking] = useState(false);
  const [reveal, setReveal] = useState<Record<string, boolean>>({});

  function load(s: SettingsResponse) {
    setData(s);
    const v = initialValues(s);
    setValues(v);
    setSaved(v);
  }

  useEffect(() => {
    getJSON<SettingsResponse>("/api/settings").then(load);
  }, []);

  if (!data) return <p className="muted">Loading…</p>;
  const running = active && (active.status === "running" || active.status === "queued") ? active : null;
  const dirty = Object.keys(values).some((k) => values[k] !== saved[k]);
  const set = (key: string, value: string) => {
    setValues({ ...values, [key]: value });
    setNotice(null);
  };

  async function save(ev: React.FormEvent) {
    ev.preventDefault();
    setBusy(true);
    setNotice(null);
    try {
      const changes: Values = {};
      for (const k of Object.keys(values)) if (values[k] !== saved[k]) changes[k] = values[k];
      const r = await sendJSON("PUT", "/api/settings", changes);
      if (r.status === 200) {
        load(r.data);
        setErrors({});
        setReveal({});
        setNotice({ kind: "ok", text: "Saved. The next search uses these settings." });
      } else if (r.status === 422) {
        setErrors(r.data.errors ?? {});
        setNotice({ kind: "error", text: "Not saved: please fix the fields marked in red." });
      } else if (r.status === 409) {
        setNotice({ kind: "error", text: r.data.detail });
      } else setNotice({ kind: "error", text: `Server error ${r.status}` });
    } finally {
      setBusy(false);
    }
  }

  async function testOllama() {
    setChecking(true);
    setCheck(null);
    try {
      const r = await postJSON("/api/settings/ollama-models", { url: values.OLLAMA_URL ?? "" });
      setCheck(r.status === 200 ? r.data : { ok: false, error: `Server error ${r.status}` });
    } finally {
      setChecking(false);
    }
  }

  function input(f: SettingField) {
    const value = values[f.key] ?? "";
    const common = { id: f.key, name: f.key, value, onChange: (e: { target: { value: string } }) => set(f.key, e.target.value) };
    if (f.type === "select")
      return (
        <select {...common}>
          {!value && <option value="">default ({f.default})</option>}
          {f.options!.map((o) => (
            <option key={o} value={o}>
              {o}
            </option>
          ))}
        </select>
      );
    if (f.type === "secret")
      return (
        <span className="secret">
          <input
            {...common}
            type={reveal[f.key] ? "text" : "password"}
            autoComplete="off"
            placeholder={f.is_set ? `Saved (${f.hint}) - type a new key to replace it` : "Not set"}
          />
          {value && (
            <button type="button" className="link" onClick={() => setReveal({ ...reveal, [f.key]: !reveal[f.key] })}>
              {reveal[f.key] ? "hide" : "show"}
            </button>
          )}
        </span>
      );
    if (f.key === "OLLAMA_MODEL" && check?.ok)
      return (
        <select {...common}>
          {!check.models!.includes(value) && <option value={value}>{value || "Choose a model"}</option>}
          {check.models!.map((m) => (
            <option key={m} value={m}>
              {m}
            </option>
          ))}
        </select>
      );
    return (
      <input
        {...common}
        inputMode={f.type === "int" ? "numeric" : undefined}
        placeholder={f.default ? `default: ${f.default}` : ""}
        autoComplete="off"
      />
    );
  }

  return (
    <form className="search-form settings" onSubmit={save} noValidate>
      <h2>Settings</h2>
      <p className="muted small">
        Saved to <code>{data.env_file}</code> in the project folder and used from the next search, without a restart.
        API keys are never shown in full.
      </p>
      {running && (
        <div className="notice">
          A search is running (<a href={`#/run/${running.run_id}`}>{running.run_id}</a>). You can edit here, but saving
          waits until it finishes or you stop it.
        </div>
      )}
      {notice && <div className={`notice ${notice.kind}`}>{notice.text}</div>}
      {data.groups.map((g) => (
        <fieldset key={g.title}>
          <legend>{g.title}</legend>
          {g.fields.map((f) => (
            <div key={f.key} className={errors[f.key] ? "field invalid" : "field"}>
              <label className="label" htmlFor={f.key}>
                {f.label}
                {values[f.key] !== saved[f.key] && <span className="changed"> · changed</span>}
              </label>
              {input(f)}
              <span className="hint">{errors[f.key] ?? f.help}</span>
              {f.key === "OLLAMA_URL" && (
                <div className="check">
                  <button type="button" onClick={testOllama} disabled={checking}>
                    {checking ? "Testing…" : "Test connection"}
                  </button>
                  {check &&
                    (check.ok ? (
                      <span className="ok-text">
                        Connected · {check.models!.length} model{check.models!.length === 1 ? "" : "s"}; pick one below
                      </span>
                    ) : (
                      <span className="err">{check.error}</span>
                    ))}
                </div>
              )}
            </div>
          ))}
        </fieldset>
      ))}
      <div className="actions">
        <button type="submit" className="primary" disabled={busy || !dirty || !!running}>
          {busy ? "Saving…" : "Save settings"}
        </button>
        <button
          type="button"
          disabled={busy || !dirty}
          onClick={() => {
            setValues(saved);
            setErrors({});
            setNotice(null);
          }}
        >
          Discard changes
        </button>
      </div>
    </form>
  );
}
