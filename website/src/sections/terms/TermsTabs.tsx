import { Fragment, type CSSProperties } from "react";

import TabBar from "@/components/TabBar";
import { TERMS_CONTENT, TERMS_HEIGHTS, TERMS_TABS, type TermsTabId } from "@/data/terms";
import { parseEmphasis, type EmphasisTone } from "@/lib/emphasis";
import { FONT } from "@/lib/style";
import { COLOR } from "@/styles/tokens";

interface TermsTabsProps {
  tab: TermsTabId;
  top: number;
  left?: number;
  width?: number;
  onTabChange: (id: TermsTabId) => void;
  /** 모바일 — 무대 좌표 대신 문서 흐름에 놓는다(폭 100%, 높이는 내용대로) */
  isFlow?: boolean;
}

/** 약관·법적 고지 카드. 인증 화면도 자리와 폭만 바꿔 같은 카드를 쓴다. */
export default function TermsTabs({ tab, top, left = 80, width = 1760, onTabChange, isFlow = false }: TermsTabsProps) {
  return (
    <section
      className={isFlow ? "terms-tabs--flow" : undefined}
      style={
        isFlow
          ? flowRootStyle
          : {
              ...rootStyle,
              top: `${top}px`,
              left: `${left}px`,
              width: `${width}px`,
              minHeight: `${TERMS_HEIGHTS[tab]}px`,
            }
      }
    >
      <TabBar
        items={TERMS_TABS}
        activeId={tab}
        onSelect={onTabChange}
        style={isFlow ? flowTabRowStyle : tabRowStyle}
        activeTabStyle={isFlow ? flowActiveTabStyle : activeTabStyle}
        inactiveTabStyle={isFlow ? flowInactiveTabStyle : inactiveTabStyle}
      />

      <div style={{ height: "1px", width: "100%", background: "rgba(26,48,95,0.5)" }} />

      {/* 조문 사이는 넓게, 한 조문 안의 줄은 촘촘하게 — 그래야 조 단위로 읽힌다. */}
      <div style={bodyStyle}>
        {TERMS_CONTENT[tab].map((section, sectionIndex) => {
          if (section.kind === "title") {
            return (
              <p key={sectionIndex} style={titleStyle}>
                {section.text}
              </p>
            );
          }
          if (section.kind === "article") {
            return (
              <p key={sectionIndex} style={articleStyle}>
                {section.text}
              </p>
            );
          }
          return (
            <div key={sectionIndex} style={paragraphStyle}>
              {section.lines.map((line, lineIndex) => (
                <p
                  key={lineIndex}
                  style={{ ...lineStyle, marginBottom: lineIndex === section.lines.length - 1 ? 0 : "10px" }}
                >
                  <EmphasizedLine text={line} />
                </p>
              ))}
            </div>
          );
        })}
      </div>
    </section>
  );
}

/** 본문 한 줄. 데이터의 강조 표기를 흰색·빨간색 굵은 글로 바꾼다. */
function EmphasizedLine({ text }: { text: string }) {
  return parseEmphasis(text).map((run, index) =>
    run.tone ? (
      <strong key={index} style={EMPHASIS_STYLE[run.tone]}>
        {run.text}
      </strong>
    ) : (
      <Fragment key={index}>{run.text}</Fragment>
    ),
  );
}

// 짚어 둘 것은 흰색, 경고는 빨강. 빨강은 남색 바탕에서 눈이 시리지 않게 채도를 낮춘 공용 danger(대비 7.3:1).
const EMPHASIS_STYLE: Record<EmphasisTone, CSSProperties> = {
  key: { color: COLOR.white, fontWeight: 700 },
  warn: { color: COLOR.danger, fontWeight: 600 },
};

const rootStyle: CSSProperties = {
  position: "absolute",
  background: "rgba(5,11,26,0.3)",
  border: "1px solid rgba(26,48,95,0.6)",
  borderRadius: "16px",
  overflow: "hidden",
  display: "flex",
  flexDirection: "column",
  alignItems: "flex-start",
  boxSizing: "border-box",
};

const flowRootStyle: CSSProperties = { ...rootStyle, position: "relative", width: "100%" };

const tabRowStyle: CSSProperties = {
  display: "flex",
  gap: "20px",
  padding: "20px 40px",
  width: "100%",
  boxSizing: "border-box",
  overflow: "hidden",
};

/** 모바일 — 긴 약관 이름 다섯 개를 한 줄에 두고 옆으로 민다 */
const flowTabRowStyle: CSSProperties = {
  display: "flex",
  gap: "8px",
  padding: "14px 16px",
  width: "100%",
  boxSizing: "border-box",
  overflowX: "auto",
  overflowY: "hidden",
  scrollbarWidth: "none",
  WebkitOverflowScrolling: "touch",
};
const flowTabStyle: CSSProperties = {
  flexShrink: 0,
  whiteSpace: "nowrap",
  minHeight: "44px",
  padding: "0 16px",
  fontSize: "15px",
};

const tabBaseStyle: CSSProperties = {
  display: "flex",
  alignItems: "center",
  padding: "12px 18px",
  borderRadius: "999px",
  fontFamily: FONT.mono,
  fontWeight: 700,
  fontSize: "16px",
  whiteSpace: "nowrap",
  cursor: "pointer",
  boxSizing: "border-box",
};
const activeTabStyle: CSSProperties = { ...tabBaseStyle, background: COLOR.navy, color: COLOR.white };
const inactiveTabStyle: CSSProperties = {
  ...tabBaseStyle,
  background: "#090f20",
  border: `1px solid ${COLOR.border}`,
  color: COLOR.textMuted,
};
const flowActiveTabStyle: CSSProperties = { ...activeTabStyle, ...flowTabStyle };
const flowInactiveTabStyle: CSSProperties = { ...inactiveTabStyle, ...flowTabStyle };

const bodyStyle: CSSProperties = {
  display: "flex",
  flexDirection: "column",
  gap: "18px",
  padding: "36px 48px 44px",
  width: "100%",
  boxSizing: "border-box",
  overflow: "hidden",
};

const titleStyle: CSSProperties = {
  margin: 0,
  fontFamily: FONT.mono,
  fontWeight: 700,
  fontSize: "22px",
  lineHeight: 1.4,
  color: COLOR.textBright,
  width: "100%",
};

// 조문 제목은 본문보다 밝고 굵게, 위로 한 칸 더 띄운다.
const articleStyle: CSSProperties = {
  margin: 0,
  marginTop: "14px",
  fontFamily: FONT.reading,
  fontWeight: 700,
  fontSize: "17px",
  lineHeight: 1.6,
  color: COLOR.accent,
  letterSpacing: "0.3px",
  width: "100%",
};

// 여러 줄을 내리읽는 글이라 모노가 아니라 읽기 글꼴을 쓴다.
const paragraphStyle: CSSProperties = {
  fontFamily: FONT.reading,
  letterSpacing: "-0.1px",
  fontWeight: 400,
  fontSize: "16px",
  // 공용 textMuted(대비 7.9:1)보다 한 단 밝혀 긴 글을 덜 피곤하게 읽는다(9.7:1).
  color: "#a9b4c5",
  width: "100%",
  whiteSpace: "pre-wrap",
  // 한 줄이 너무 길면 눈이 다음 줄을 못 찾는다.
  maxWidth: "1500px",
};

const lineStyle: CSSProperties = {
  margin: 0,
  lineHeight: 1.9,
};
