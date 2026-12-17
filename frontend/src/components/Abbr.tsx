import { Fragment, type ReactNode } from "react";

/** UX-26: plain-words help for codes the screens already print. The printed text is never changed. */
const MEANING: Record<string, string> = {
  IPNO: "Inpatient number", "DISC.DT": "Discharge date", DRNAME: "Doctor name", PATIENTID: "Patient ID", REGNO: "Registration number",
  MRN: "Medical record number", OD: "Once daily", BD: "Twice daily", TDS: "Three times daily", QDS: "Four times daily", PRN: "As needed", STAT: "Immediately",
};
const FREQUENCY = new Set(["OD", "BD", "TDS", "QDS", "PRN", "STAT"]);

export function Abbr({ code, children }: { code?: string; children: ReactNode }) {
  const key = String(code ?? (typeof children === "string" ? children : "")).toUpperCase();
  const meaning = MEANING[key];
  if (!meaning) return <>{children}</>;
  return <abbr className="abbr" tabIndex={0} title={meaning} aria-label={`${typeof children === "string" ? children : key}, ${meaning}`}>{children}</abbr>;
}

/** Wraps only whole-word frequency codes (OD, BD, TDS, QDS, PRN, STAT); every other character is kept as it is. */
export function Frequency({ text }: { text?: string | null }) {
  if (!text) return <>{text ?? ""}</>;
  return <>{text.split(/(\s+|;|,)/).map((part, i) => (FREQUENCY.has(part.toUpperCase()) ? <Abbr key={i}>{part}</Abbr> : <Fragment key={i}>{part}</Fragment>))}</>;
}
