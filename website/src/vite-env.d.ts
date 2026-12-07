/// <reference types="vite/client" />

interface ImportMetaEnv {
  /** 게임 본편 주소. 비어 있으면 게임 시작 단추가 게임 소개로 보낸다. */
  readonly VITE_GAME_URL?: string;
  /** 로비 서버 주소(wss://…) — 관리자 서버 상태 칸이 닿는지만 본다 */
  readonly VITE_LOBBY_URL?: string;
  /** "off" 면 테스트 계정을 만들지 않는다. */
  readonly VITE_TEST_ACCOUNT?: string;
  readonly VITE_GOOGLE_CLIENT_ID?: string;
  readonly VITE_NAVER_CLIENT_ID?: string;
  /** "open" 이면 네이버 로그인을 모두에게 연다. 비우면 검수 전 「준비 중」(?naver=preview 로만 시험). */
  readonly VITE_NAVER_LOGIN?: string;
  /** "1" 이면 종료 고정 배포본 — 서버 · 시계와 상관없이 시험운영 종료 화면으로 닫는다 */
  readonly VITE_SERVICE_ENDED?: string;
}

interface ImportMeta {
  readonly env: ImportMetaEnv;
}
