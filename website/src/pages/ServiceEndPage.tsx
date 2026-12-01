/**
 * 시험운영 종료 안내(미르 12/1). 예고 기간(12/15~)에는 「곧 끝난다 · 12/31 까지 할 일」, 1/1 부터는 「끝났다 · 파기 · 문의처」.
 * 닫힌 화면(로그인 · 마이페이지 · 게임 시작)에서 이리로 온다. 예고 전(open)에 주소로 열어도 예고 글을 보인다.
 */
import type { CSSProperties } from "react";

import Stage from "@/components/Stage";
import {
  SERVICE_END_CONTACT,
  SERVICE_END_NOTES,
  SERVICE_END_PURGED,
  SERVICE_END_SCHEDULE,
  SERVICE_END_TEXT,
} from "@/data/serviceEnd";
import PageFooter from "@/layout/PageFooter";
import { FONT, gradientText } from "@/lib/style";
import { useIsMobileLayout } from "@/mobile/layoutMode";
import MobilePage from "@/mobile/MobilePage";
import { primaryButtonStyle as mobilePrimaryStyle, sectionStyle } from "@/mobile/mobileStyles";
import { QUERY, ROUTES, useSiteNavigate, withQuery } from "@/navigation/routes";
import { useSessionUser } from "@/services/session";
import { useServicePhase } from "@/services/siteStatus";
import { COLOR, GRADIENT, SHADOW } from "@/styles/tokens";

/** 마이페이지 계정 설정 — 「데이터 관리 · 내보내기」가 있는 탭 */
const EXPORT_PATH = withQuery(ROUTES.myPage, { [QUERY.tab]: "account" });

export default function ServiceEndPage() {
  const isMobile = useIsMobileLayout();
  const isEnded = useServicePhase() === "ended";
  const navigate = useSiteNavigate();
  const user = useSessionUser();
  // 로그인 안 했으면 로그인부터 — 마치면 계정 설정으로 돌아온다
  const goExport = () => navigate(user ? EXPORT_PATH : withQuery(ROUTES.login, { [QUERY.next]: EXPORT_PATH }));

  const body = <Body isEnded={isEnded} isMobile={isMobile} onExport={goExport} />;
  if (isMobile) return <MobilePage>{body}</MobilePage>;
  return (
    <Stage height={1400}>
      {body}
      <PageFooter />
    </Stage>
  );
}

interface BodyProps {
  isEnded: boolean;
  isMobile: boolean;
  onExport: () => void;
}

function Body({ isEnded, isMobile, onExport }: BodyProps) {
  const text = isEnded ? SERVICE_END_TEXT.ended : SERVICE_END_TEXT.ending;
  const size = isMobile ? MOBILE_SIZE : DESKTOP_SIZE;
  return (
    <div style={isMobile ? { ...sectionStyle, paddingTop: 40, display: "grid", gap: 28 } : desktopColumnStyle}>
      <header style={{ display: "grid", gap: size.gap }}>
        <p style={{ ...eyebrowStyle, fontSize: size.small }}>{isEnded ? "SERVICE ENDED" : "SERVICE NOTICE"}</p>
        <h1 style={{ ...titleStyle, fontSize: size.title }}>{text.title}</h1>
        <p style={{ ...leadStyle, fontSize: size.body }}>{text.lead}</p>
      </header>

      {/* 예고 기간에만 — 1/1 부터는 서버가 내보내기를 닫는다 */}
      {!isEnded && (
        <div style={{ display: "grid", gap: 10, justifyItems: isMobile ? "stretch" : "start" }}>
          <button
            type="button"
            className={isMobile ? undefined : "button"}
            style={isMobile ? mobilePrimaryStyle : desktopButtonStyle}
            onClick={onExport}
          >
            <span className={isMobile ? undefined : "button__label"}>데이터 내보내기</span>
          </button>
          <p style={{ ...noteStyle, fontSize: size.small }}>
            마이페이지 · 계정 설정에서 내 계정 · 게임 기록 · 문의를 파일 하나로 받을 수 있습니다. 12월 31일까지만
            됩니다.
          </p>
        </div>
      )}

      <section style={{ display: "grid", gap: size.gap }}>
        <h2 style={{ ...headingStyle, fontSize: size.heading }}>일정</h2>
        <dl style={listStyle}>
          {SERVICE_END_SCHEDULE.map((row) => (
            <div key={row.when} style={isMobile ? mobileRowStyle : rowStyle}>
              <dt style={{ ...whenStyle, fontSize: size.small }}>{row.when}</dt>
              <dd style={{ ...whatStyle, fontSize: size.body }}>{row.what}</dd>
            </div>
          ))}
        </dl>
      </section>

      <section style={{ display: "grid", gap: size.gap }}>
        <h2 style={{ ...headingStyle, fontSize: size.heading }}>파기하는 정보</h2>
        <ul style={{ ...bulletStyle, fontSize: size.body }}>
          {SERVICE_END_PURGED.map((item) => (
            <li key={item}>{item}</li>
          ))}
        </ul>
        {SERVICE_END_NOTES.map((note) => (
          <p key={note} style={{ ...noteStyle, fontSize: size.small }}>
            {note}
          </p>
        ))}
      </section>

      <section style={{ display: "grid", gap: size.gap }}>
        <h2 style={{ ...headingStyle, fontSize: size.heading }}>문의</h2>
        <p style={{ ...leadStyle, fontSize: size.body }}>
          {isEnded ? SERVICE_END_CONTACT.ended : SERVICE_END_CONTACT.ending}
        </p>
        <a href={`mailto:${SERVICE_END_CONTACT.email}`} style={{ ...mailStyle, fontSize: size.heading }}>
          {SERVICE_END_CONTACT.email}
        </a>
      </section>
    </div>
  );
}

const DESKTOP_SIZE = { title: "44px", heading: "22px", body: "18px", small: "15px", gap: 14 };
const MOBILE_SIZE = { title: "26px", heading: "18px", body: "15px", small: "13px", gap: 10 };

// top 은 좌표로 못 박는다(ErrorPage 와 같은 까닭 — 무대 높이가 내용에 맞춰 줄어든다)
const desktopColumnStyle: CSSProperties = {
  position: "absolute",
  left: "50%",
  top: "200px",
  transform: "translateX(-50%)",
  width: "820px",
  display: "grid",
  gap: "44px",
};

const eyebrowStyle: CSSProperties = { margin: 0, fontFamily: FONT.mono, letterSpacing: "3px", color: COLOR.accent };

const titleStyle: CSSProperties = {
  margin: 0,
  fontFamily: FONT.display,
  fontWeight: "inherit",
  lineHeight: 1.25,
  wordBreak: "keep-all",
  ...gradientText(GRADIENT.titleNavy),
};

const leadStyle: CSSProperties = {
  margin: 0,
  fontFamily: FONT.reading,
  lineHeight: 1.75,
  color: COLOR.textMuted,
  wordBreak: "keep-all",
};

const headingStyle: CSSProperties = {
  margin: 0,
  fontFamily: FONT.display,
  fontWeight: "inherit",
  color: COLOR.textBright,
};

const listStyle: CSSProperties = { margin: 0, display: "grid", gap: "2px" };

const rowStyle: CSSProperties = {
  display: "grid",
  gridTemplateColumns: "220px 1fr",
  gap: "20px",
  padding: "14px 0",
  borderTop: `1px solid ${COLOR.border}`,
  alignItems: "baseline",
};

const mobileRowStyle: CSSProperties = {
  display: "grid",
  gap: "4px",
  padding: "12px 0",
  borderTop: `1px solid ${COLOR.border}`,
};

const whenStyle: CSSProperties = { fontFamily: FONT.mono, color: COLOR.warning };

const whatStyle: CSSProperties = {
  margin: 0,
  fontFamily: FONT.reading,
  color: COLOR.textBright,
  wordBreak: "keep-all",
};

const bulletStyle: CSSProperties = {
  margin: 0,
  paddingLeft: "1.2em",
  display: "grid",
  gap: "6px",
  fontFamily: FONT.reading,
  lineHeight: 1.6,
  color: COLOR.textBright,
};

const noteStyle: CSSProperties = { margin: 0, fontFamily: FONT.reading, lineHeight: 1.6, color: COLOR.textSubtle };

const mailStyle: CSSProperties = { fontFamily: FONT.mono, color: COLOR.textBright, textDecoration: "underline" };

const desktopButtonStyle: CSSProperties = {
  display: "flex",
  alignItems: "center",
  justifyContent: "center",
  padding: "14px 36px",
  borderRadius: "100px",
  backgroundImage: GRADIENT.pillButton("140deg"),
  boxShadow: SHADOW.pillGlow,
  fontFamily: FONT.mono,
  fontWeight: 700,
  fontSize: "18px",
  color: COLOR.white,
  whiteSpace: "nowrap",
  cursor: "pointer",
};
