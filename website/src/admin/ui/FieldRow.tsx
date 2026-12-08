import type { ReactNode } from "react";

interface FieldRowProps {
  label: string;
  /** 실제 설정 이름(환경 값)일 때만 적는다. */
  name?: string;
  /** 값을 고정폭 글꼴로 — 시각 · ID 처럼 자리를 맞춰 읽는 값 */
  isMono?: boolean;
  children: ReactNode;
}

/** 「항목 — 값」 한 줄. dl 안에 둔다. */
export default function FieldRow({ label, name, isMono, children }: FieldRowProps) {
  return (
    <div className="adm-field-row">
      <dt>
        {label}
        {name && <span className="adm-field-row__key">{name}</span>}
      </dt>
      <dd className={isMono ? "is-mono" : undefined}>{children}</dd>
    </div>
  );
}
