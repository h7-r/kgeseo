/**
 * 시험운영 종료 예고 띠(미르 12/1 — 12/15 부터). 화면 아래에 붙는다 — 위 머리띠는 무대 배율 · 숨김 규칙이 얽혀 있어 건드리지 않는다.
 * 예고 기간: 「12/31 까지 내보내기 · 탈퇴 · 문의」 + 내보내기 · 자세히. 종료 뒤: 열린 화면(홈 · 소개 · 약관)에서 종료 안내로 잇는다.
 * 닫기를 누르면 이 탭에서는 같은 단계 동안 다시 띄우지 않는다. 종료 안내 화면에서는 띄우지 않는다.
 */
import { useState, type CSSProperties } from "react";
import { useLocation } from "react-router-dom";

import { SERVICE_END_TEXT } from "@/data/serviceEnd";
import { FONT } from "@/lib/style";
import { useIsMobileLayout } from "@/mobile/layoutMode";
import { safeBottom } from "@/mobile/mobileStyles";
import { QUERY, ROUTES, useSiteNavigate, withQuery } from "@/navigation/routes";
import { useSessionUser } from "@/services/session";
import { useServicePhase } from "@/services/siteStatus";
import { COLOR } from "@/styles/tokens";

const DISMISS_KEY = "waegok.serviceEndBannerClosed";
const EXPORT_PATH = withQuery(ROUTES.myPage, { [QUERY.tab]: "account" });

function readDismissed(): string | null {
  try {
    return sessionStorage.getItem(DISMISS_KEY);
  } catch {
    return null;
  }
}

export default function ServiceEndBanner() {
  const phase = useServicePhase();
  const { pathname } = useLocation();
  const isMobile = useIsMobileLayout();
  const navigate = useSiteNavigate();
  const user = useSessionUser();
  const [dismissed, setDismissed] = useState(readDismissed);

  if (phase === "open" || pathname === ROUTES.serviceEnd || dismissed === phase) return null;
  const isEnded = phase === "ended";

  const close = () => {
    try {
      sessionStorage.setItem(DISMISS_KEY, phase);
    } catch {
      // 저장이 막혀도 이번 화면에서는 닫는다
    }
    setDismissed(phase);
  };
  const goExport = () => navigate(user ? EXPORT_PATH : withQuery(ROUTES.login, { [QUERY.next]: EXPORT_PATH }));

  return (
    <aside
      role="region"
      aria-label="시험운영 종료 안내"
      style={{ ...barStyle, ...(isMobile ? mobileBarStyle : desktopBarStyle) }}
    >
      <p style={{ ...messageStyle, fontSize: isMobile ? "13px" : "15px" }}>
        {isEnded ? SERVICE_END_TEXT.ended.banner : SERVICE_END_TEXT.ending.banner}
      </p>
      <div style={actionsStyle}>
        {!isEnded && (
          <button type="button" style={primaryStyle} onClick={goExport}>
            데이터 내보내기
          </button>
        )}
        <button type="button" style={secondaryStyle} onClick={() => navigate(ROUTES.serviceEnd)}>
          {isEnded ? "종료 안내" : "자세히"}
        </button>
        <button type="button" style={closeStyle} aria-label="안내 닫기" onClick={close}>
          ×
        </button>
      </div>
    </aside>
  );
}

const barStyle: CSSProperties = {
  position: "fixed",
  zIndex: 30,
  display: "flex",
  flexWrap: "wrap",
  alignItems: "center",
  gap: "10px 18px",
  boxSizing: "border-box",
  background: "rgba(9,15,32,0.94)",
  border: "1px solid rgba(251,191,36,0.45)",
  boxShadow: "0 12px 36px rgba(0,0,0,0.5)",
  backdropFilter: "blur(8px)",
};

const desktopBarStyle: CSSProperties = {
  left: "50%",
  bottom: "24px",
  transform: "translateX(-50%)",
  // 양옆을 넉넉히 비운다 — 홈 히어로 오른쪽 아래 「건너뛰기」와 겹치지 않게
  width: "min(880px, calc(100vw - 440px))",
  padding: "14px 18px 14px 24px",
  borderRadius: "16px",
};

const mobileBarStyle: CSSProperties = {
  left: "12px",
  right: "12px",
  bottom: safeBottom(12),
  padding: "12px 12px 12px 16px",
  borderRadius: "14px",
};

const messageStyle: CSSProperties = {
  flex: "1 1 280px",
  margin: 0,
  fontFamily: FONT.reading,
  lineHeight: 1.55,
  color: COLOR.textBright,
  wordBreak: "keep-all",
};

const actionsStyle: CSSProperties = { display: "flex", alignItems: "center", gap: "8px", marginLeft: "auto" };

const pillBase: CSSProperties = {
  minHeight: "40px",
  padding: "0 16px",
  borderRadius: "20px",
  fontFamily: FONT.mono,
  fontSize: "14px",
  fontWeight: 700,
  whiteSpace: "nowrap",
  cursor: "pointer",
};

const primaryStyle: CSSProperties = { ...pillBase, background: COLOR.warning, color: COLOR.bg, border: "none" };

const secondaryStyle: CSSProperties = {
  ...pillBase,
  background: "transparent",
  color: COLOR.textBright,
  border: "1px solid rgba(255,255,255,0.28)",
};

const closeStyle: CSSProperties = {
  width: "40px",
  height: "40px",
  border: "none",
  background: "transparent",
  color: COLOR.textMuted,
  fontSize: "22px",
  lineHeight: 1,
  cursor: "pointer",
};
