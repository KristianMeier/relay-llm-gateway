import { useId, useState, type ReactNode } from "react";
import type { Excerpt } from "./excerpts";

const REPO = "https://github.com/KristianMeier/relay-llm-gateway/blob/main/";

export function Chapter({ id, title, children }: { id: string; title: string; children: ReactNode }) {
  return (
    <section id={id} className="chapter" aria-labelledby={`${id}-title`}>
      <h2 id={`${id}-title`}>{title}</h2>
      {children}
    </section>
  );
}

/** A demo area. Everything in it talks to the running gateway. */
export function Demo({ title, children }: { title: string; children: ReactNode }) {
  return (
    <div className="demo" role="group" aria-label={title}>
      <h3>{title}</h3>
      {children}
    </div>
  );
}

/** A word with its explanation one click away, in the sentence where it is used. */
export function Term({ word, children }: { word: string; children: ReactNode }) {
  const [open, setOpen] = useState(false);
  const id = useId();
  return (
    <>
      <button className="term" aria-expanded={open} aria-controls={id} onClick={() => setOpen(!open)}>{word}</button>
      {open && <span className="term-text" id={id}> ({children})</span>}
    </>
  );
}

export function Source({ excerpt, children }: { excerpt: Excerpt; children: ReactNode }) {
  return (
    <details className="more">
      <summary>Sådan ser det ud i koden</summary>
      <p>{children}</p>
      <pre tabIndex={0}><code>{excerpt.code}</code></pre>
      <p><a href={REPO + excerpt.file}>{excerpt.file} på GitHub</a></p>
    </details>
  );
}

export function Quiz({ question, children }: { question: string; children: ReactNode }) {
  return (
    <details className="more">
      <summary>Prøv dig selv: {question}</summary>
      <p>{children}</p>
    </details>
  );
}

export function Choice<T extends string>({ legend, value, options, onChange }: {
  legend: string; value: T; options: [T, string][]; onChange: (v: T) => void;
}) {
  const name = useId();
  return (
    <fieldset className="choice">
      <legend>{legend}</legend>
      <div>
        {options.map(([v, label]) => (
          <label key={v}>
            <input type="radio" name={name} checked={v === value} onChange={() => onChange(v)} />
            <span>{label}</span>
          </label>
        ))}
      </div>
    </fieldset>
  );
}

export function Meter({ label, value, max, mark, text }: {
  label: string; value: number; max: number; mark?: number; text: string;
}) {
  const share = max > 0 ? Math.min(1, value / max) : 0;
  const level = share >= 1 ? "full" : mark && share >= mark ? "warn" : "fine";
  return (
    <div className="meter">
      <div className="meter-text"><span>{label}</span><span>{text}</span></div>
      <div className="meter-track" role="meter" aria-label={label} aria-valuemin={0} aria-valuemax={max} aria-valuenow={value} aria-valuetext={text}>
        <div className={`meter-fill meter-${level}`} style={{ width: `${share * 100}%` }} />
        {mark && <div className="meter-mark" style={{ left: `${mark * 100}%` }} />}
      </div>
    </div>
  );
}

export const kr = (n: number) => `${n.toLocaleString("da-DK", { minimumFractionDigits: 2, maximumFractionDigits: 2 })} kr.`;
export const num = (n: number, digits = 0) =>
  n.toLocaleString("da-DK", { minimumFractionDigits: digits, maximumFractionDigits: digits });
