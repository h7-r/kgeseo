/**
 * 시험운영 종료 안내 글(미르 12/1). 예고 띠(ServiceEndBanner)와 안내 화면(ServiceEndPage)이 같이 쓴다.
 * 날짜 · 파기 항목은 처리방침(data/terms DEMO)과 어긋나면 안 된다 — 바꾸면 둘 다.
 * 1/1 부터는 문의 · 탈퇴 · 데이터 내보내기도 서버가 닫는다(미르 · 세진 12/1) — 그래서 「12/31 까지」를 꼭 적는다.
 */
import { SUPPORT_EMAIL } from "@/data/contact";

export const SERVICE_END_TEXT = {
  ending: {
    title: "시험운영이 12월 31일에 끝납니다",
    lead: "「왜곡」 시험운영은 2026년 12월 31일(목)까지입니다. 그동안 함께해 주셔서 고맙습니다. 1월 1일에 모든 데이터가 파기되니, 남겨 두고 싶은 기록은 그 전에 내려받아 주세요.",
    banner:
      "「왜곡」 시험운영이 12월 31일에 끝납니다. 데이터 내보내기 · 회원 탈퇴 · 문의는 12월 31일까지 할 수 있습니다.",
  },
  ended: {
    title: "시험운영이 종료되었습니다",
    lead: "「왜곡」 시험운영은 2026년 12월 31일에 끝났습니다. 그동안 함께해 주셔서 고맙습니다. 가입 · 로그인 · 게임 접속은 닫혔고, 회원 정보와 게임 기록은 개인정보 처리방침에 따라 파기합니다.",
    banner: "「왜곡」 시험운영이 종료되었습니다.",
  },
} as const;

/** 일정 — 예고 기간에는 앞의 세 줄이 「할 일」, 종료 뒤에는 지난 일정이다 */
export const SERVICE_END_SCHEDULE: readonly { when: string; what: string }[] = [
  { when: "12월 31일(목) 23:59까지", what: "게임 플레이 · 데이터 내보내기 · 회원 탈퇴 · 1:1 문의" },
  { when: "1월 1일(금) 00:00부터", what: "회원가입 · 로그인 · 게임 접속 종료" },
  { when: "1월 1일(금)", what: "회원 정보와 게임 기록 등 개인정보 전체 파기" },
];

/** 파기하는 정보 — 처리방침의 보유 항목과 같은 묶음 */
export const SERVICE_END_PURGED: readonly string[] = [
  "계정 정보(이메일 · 닉네임 · 지역 · 로그인 수단)",
  "게임 기록(저장본 · 캐릭터 · 보유 아이템 · 플레이 기록)",
  "설문 · 분석 기록",
  "1:1 문의와 답변",
];

export const SERVICE_END_NOTES: readonly string[] = [
  "백업본은 개인정보 처리방침에 따라 파기 뒤 최대 30일 안에 함께 지워집니다.",
  "파기한 데이터는 되살릴 수 없습니다.",
];

export const SERVICE_END_CONTACT = {
  email: SUPPORT_EMAIL,
  ending: "12월 31일까지는 고객센터 1:1 문의로, 1월 1일부터는 아래 이메일로만 받습니다.",
  ended: "문의는 아래 이메일(개인정보 보호책임자 연락처)로 보내 주세요.",
} as const;
