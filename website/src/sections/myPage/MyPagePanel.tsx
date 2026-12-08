import { useState, type CSSProperties } from "react";
import { useNavigate } from "react-router-dom";

import TabBar from "@/components/TabBar";
import { MY_PAGE_TABS, type AccountAction, type MyPageTabId } from "@/data/myPage";
import { FONT } from "@/lib/style";
import { QUERY, ROUTES, launchGame, useSiteNavigate, withQuery } from "@/navigation/routes";
import { downloadJson, exportFileName, exportMyData } from "@/services/account/exportMyData";
import { hasPasswordSignIn } from "@/services/account/meProfile";
import { clearResetState } from "@/services/passwordReset";
import { endLocalSession, signOut, useSessionUser } from "@/services/session";
import { COLOR } from "@/styles/tokens";

import { InquiriesTab } from "./InquiriesTab";
import { AccountTab, SubscriptionTab, type ExportState } from "./MyPageTabs";
import PasswordModal from "./PasswordModal";
import ProfileCard, { type ProfileStat } from "./ProfileCard";
import { AchievementsTab, ItemsTab, ProgressGate, ProgressTab } from "./ProgressTabs";
import { useMyInquiries } from "./useMyInquiries";
import { useMyProgress } from "./useMyProgress";
import WithdrawModal from "./WithdrawModal";
import { WITHDRAWN_STATE } from "./withdrawnState";

type OpenModal = "password" | "withdraw" | null;

interface MyPagePanelProps {
  tab: MyPageTabId;
  top: number;
  onTabChange: (tab: MyPageTabId) => void;
}

/** 마이페이지. 다섯 탭이 같은 껍데기를 쓰고 내용만 바뀐다. 이 구간만 바탕이 #11121a 계열이다. */
export default function MyPagePanel({ tab, top, onTabChange }: MyPagePanelProps) {
  const navigate = useSiteNavigate();
  // 라우터 state(작별 안내 표시)를 함께 넘길 때만 쓴다
  const navigateWithState = useNavigate();
  // 로그인한 사람만 들어오는 화면이다(App 의 문지기).
  const user = useSessionUser();
  const startGame = () => launchGame(navigate);

  // 내 진행 · 업적 · 아이템은 서버의 내 저장본에서 — 계정이 바뀌면 새로 읽는다.
  const { state: progressState, reload: reloadProgress } = useMyProgress(user?.id);
  const progress = progressState.status === "ready" ? progressState.progress : null;
  const stats: readonly ProfileStat[] = [
    buildStat("사건 진행률", progress ? (progress.naju?.percent ?? 0) : undefined, "%"),
    buildStat("해결한 사건", progress ? (progress.naju?.isCleared ? 1 : 0) : undefined, "건"),
    buildStat("획득한 배지", progress?.badges.filter((badge) => badge.isEarned).length, "개"),
  ];
  const hasPassword = user ? hasPasswordSignIn(user) : undefined;

  const [openModal, setOpenModal] = useState<OpenModal>(null);
  const closeModal = () => setOpenModal(null);

  // 서버의 내 문의 — 탭을 열 때 받는다. 모바일판과 같은 훅
  const myInquiries = useMyInquiries(user?.id, tab === "inquiries");

  // 「내보내기」 — 서버의 내 데이터를 JSON 파일로. 만드는 동안 줄 글이 바뀌고, 실패하면 그 자리에 이유가 남는다
  const [exportState, setExportState] = useState<ExportState>("idle");
  const handleExport = async () => {
    if (exportState === "busy") return;
    setExportState("busy");
    const result = await exportMyData();
    if (!result.ok) {
      setExportState(result.reason);
      return;
    }
    downloadJson(result.data, exportFileName());
    setExportState("idle");
  };

  const goToInquiryForm = () => navigate(withQuery(ROUTES.support, { [QUERY.tab]: "inquiry" }));

  const handleSignOut = () => {
    signOut();
    navigate(ROUTES.home);
  };

  // 서버가 쿠키를 이미 지웠다 — 홈으로 보내 작별 안내를 띄우고, 이 브라우저의 로그인 표시(다른 탭 포함)와
  // 진행 중이던 비밀번호 찾기 값을 바로 거둔다
  const handleWithdrawn = () => {
    setOpenModal(null);
    navigateWithState(ROUTES.home, { state: WITHDRAWN_STATE });
    clearResetState();
    endLocalSession();
  };

  const handleAccountAction = (action: AccountAction) => {
    if (action === "signOut") handleSignOut();
    else if (action === "changePassword") setOpenModal("password");
    else if (action === "withdraw") setOpenModal("withdraw");
    else if (action === "requestByInquiry") goToInquiryForm();
    else if (action === "exportData") void handleExport();
  };

  return (
    <section style={{ ...rootStyle, top: `${top}px` }}>
      {user && (
        <ProfileCard
          user={user}
          stats={stats}
          hasProgress={progress ? !progress.isEmpty : false}
          onStart={startGame}
          onSignOut={handleSignOut}
        />
      )}
      <TabBar
        items={MY_PAGE_TABS}
        activeId={tab}
        onSelect={onTabChange}
        style={tabRowStyle}
        activeTabStyle={activeTabStyle}
        inactiveTabStyle={inactiveTabStyle}
      />
      <div style={{ height: "1px", width: "100%", background: "#262933" }} />

      <div style={{ display: "flex", flexDirection: "column", gap: "16px", width: "100%" }}>
        {tab === "inquiries" && <InquiriesTab inquiries={myInquiries} onWrite={goToInquiryForm} />}
        {tab === "account" && (
          <AccountTab hasPassword={hasPassword} exportState={exportState} onAction={handleAccountAction} />
        )}
        {tab === "subscription" && <SubscriptionTab />}
        {(tab === "history" || tab === "achievements" || tab === "items") && (
          <ProgressGate state={progressState} onRetry={reloadProgress}>
            {(mine) =>
              tab === "history" ? (
                <ProgressTab progress={mine} onStart={startGame} />
              ) : tab === "achievements" ? (
                <AchievementsTab progress={mine} />
              ) : (
                <ItemsTab progress={mine} />
              )
            }
          </ProgressGate>
        )}
      </div>

      <PasswordModal isOpen={openModal === "password"} onClose={closeModal} user={user} />
      <WithdrawModal
        isOpen={openModal === "withdraw"}
        hasPassword={hasPassword}
        user={user}
        onClose={closeModal}
        onWithdrawn={handleWithdrawn}
      />
    </section>
  );
}

/** 프로필 숫자 한 칸. 읽는 중(값 없음)에는 숫자 자리에 「—」만 두고 단위를 뺀다 */
function buildStat(label: string, value: number | undefined, unit: string): ProfileStat {
  return value === undefined ? [label, "—", ""] : [label, String(value), unit];
}

const rootStyle: CSSProperties = {
  position: "absolute",
  left: "172px",
  width: "1577px",
  display: "flex",
  flexDirection: "column",
  gap: "20px",
  boxSizing: "border-box",
};

const tabRowStyle: CSSProperties = { display: "flex", gap: "20px", alignItems: "center" };

const tabBaseStyle: CSSProperties = {
  display: "flex",
  alignItems: "center",
  padding: "12px 20px",
  borderRadius: "999px",
  fontFamily: FONT.mono,
  fontSize: "16px",
  whiteSpace: "nowrap",
  cursor: "pointer",
  boxSizing: "border-box",
};
const activeTabStyle: CSSProperties = { ...tabBaseStyle, background: COLOR.navy, color: COLOR.white, fontWeight: 700 };
const inactiveTabStyle: CSSProperties = { ...tabBaseStyle, background: "#1a1c26", color: COLOR.textMuted };
