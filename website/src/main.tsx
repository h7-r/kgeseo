import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { BrowserRouter } from "react-router-dom";

import { startBackgroundLoading } from "@/app/boot";
import { isAdminRoute } from "@/navigation/routes";
import { forgetOldBrowserAccountStore } from "@/services/account/db";
import { watchServiceEnded } from "@/services/servicePhase";
import { restoreServerSession, startSessionWatch } from "@/services/session";

import App from "./App";

import "@/styles/index.css";
import "@/mobile/mobile.css";

startBackgroundLoading();
// 어느 API 든 410 service_ended(시험운영 종료)를 주면 바로 종료 안내로 — 세션 복원(/me)보다 먼저 건다
watchServiceEnded();
forgetOldBrowserAccountStore();
// 관리자 화면은 들어올 때 권한 검사(RequireAdmin)가 /me 를 다시 묻는다. 여기서도 부르면 같은 요청이 두 번 나간다.
if (!isAdminRoute(window.location.pathname)) {
  void restoreServerSession();
  // 다른 탭의 로그인 · 로그아웃과 탭이 다시 보일 때 서버와 맞춘다 — 세션 상태 동기화(11/18)
  startSessionWatch();
}

// 새로고침 때 이전 스크롤 위치로 복원되면 긴 페이지가 중간에서 시작한다.
if ("scrollRestoration" in window.history) window.history.scrollRestoration = "manual";
window.scrollTo(0, 0);

const root = document.getElementById("root");
if (!root) throw new Error("#root element not found");

createRoot(root).render(
  <StrictMode>
    <BrowserRouter>
      <App />
    </BrowserRouter>
  </StrictMode>,
);
