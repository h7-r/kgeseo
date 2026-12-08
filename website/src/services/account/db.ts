/**
 * 계정 화면이 함께 쓰는 작은 값. 가입 · 로그인 · 비밀번호 찾기 · 변경 · 탈퇴는 모두 서버가 맡아
 * 이 브라우저에는 계정을 저장하지 않는다.
 */

/** 계정을 브라우저(IndexedDB)에 두던 때의 DB 이름. 지금은 지우기만 한다. */
const OLD_ACCOUNT_DATABASES = ["waegok-accounts", "왜곡계정"] as const;

/** 가입 때 받는 동의 종류 */
export type ConsentKind = "terms" | "privacyCollection" | "over14";

/** 서버와 같은 셈으로 다듬은 이메일(NFC · 앞뒤 공백 · 소문자) */
export const normalizeEmail = (email: unknown) =>
  String(email || "")
    .normalize("NFC")
    .trim()
    .toLowerCase();

/**
 * 브라우저에 남은 계정 저장소(IndexedDB)를 지운다. 비밀번호 해시 · 계정 기록이 들어 있을 수 있는데 이제 아무도 열지 않는다 —
 * 탈퇴 계약 §11 「브라우저 저장소의 계정 값 정리」에 따라 부팅 때 거둔다.
 * 없는 DB 를 지우는 것은 아무 일도 하지 않는다. 막힌 브라우저(사생활 보호 등)에서는 조용히 넘어간다.
 */
export function forgetOldBrowserAccountStore(): void {
  try {
    if (typeof indexedDB === "undefined") return;
    for (const name of OLD_ACCOUNT_DATABASES) indexedDB.deleteDatabase(name);
  } catch {
    // 저장소를 못 쓰는 브라우저 — 지울 것도 없다
  }
}
