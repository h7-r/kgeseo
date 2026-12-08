/**
 * 약관 다섯 탭의 이름. 조문 전체(terms.ts)와 떼어 둔 것은
 * 첫 화면의 동의 줄이 탭 이름만 쓰는데 본문까지 같이 받지 않게 하려는 것이다.
 */
export const TERMS_TABS = [
  { id: "terms", label: "이용약관" },
  { id: "privacy", label: "개인정보처리방침" },
  { id: "disclaimer", label: "면책조항" },
  { id: "copyright", label: "저작권 및 라이선스" },
  { id: "legal", label: "법적 고지" },
] as const;

export type TermsTabId = (typeof TERMS_TABS)[number]["id"];
