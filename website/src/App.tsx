import {
  Component,
  Suspense,
  useEffect,
  useLayoutEffect,
  useRef,
  type CSSProperties,
  type ErrorInfo,
  type ReactNode,
  type RefObject,
} from "react";
import { Navigate, Route, Routes, useLocation, useNavigate, useSearchParams } from "react-router-dom";

import {
  AboutPage,
  AdminApp,
  AuthPage,
  CreditsPage,
  MediaPage,
  MyPage,
  PricingPage,
  SearchPage,
  SocialOnboardingPage,
  SupportPage,
  TermsPage,
} from "@/app/pageRegistry";
import { useReadProgress } from "@/hooks/motion";
import GameTransition from "@/layout/GameTransition";
import HeaderLayer from "@/layout/HeaderLayer";
import ServiceEndBanner from "@/layout/ServiceEndBanner";
import SiteBackdrop from "@/layout/SiteBackdrop";
import VideoModal from "@/layout/videoPlayer/VideoModal";
import { dispatchPageChange, scrollToTopSilently } from "@/lib/pageEvents";
import GameStartGuide from "@/mobile/GameStartGuide";
import { useIsMobileLayout } from "@/mobile/layoutMode";
import MobileBackdrop from "@/mobile/MobileBackdrop";
import MobileHeader from "@/mobile/MobileHeader";
import MobilePlayNotice from "@/mobile/MobilePlayNotice";
import { QUERY, ROUTES, isAdminRoute, launchGame, pageTitle, safeNextPath } from "@/navigation/routes";
import ErrorPage from "@/pages/ErrorPage";
import HomePage from "@/pages/HomePage";
import ServiceEndPage from "@/pages/ServiceEndPage";
import SocialCallbackPage from "@/pages/SocialCallbackPage";
import WithdrawnNotice from "@/sections/myPage/WithdrawnNotice";
import { getSessionUser, useSessionChecking, useSessionUser } from "@/services/session";
import { useSiteStatusRedirect } from "@/services/siteStatus";

/*
 * background-position · stroke-dashoffset · conic-gradient 각도를 돌리는 끝없는 장식은
 * 합성만으로 안 돼 매 프레임 다시 칠한다. 화면 밖(여유 200px)에 있을 때만 멈춘다.
 */
const ANIMATED_SELECTOR =
  ".u-shine-text, .divider-arc__glow, .heartbeat-line__pulse, .heartbeat-line__glow, .layered-rings__ring, .u-rotating-border";

const SESSION_CHECKING_TEXT = "로그인 상태를 확인하고 있습니다…";

/** 시험운영이 끝나면 닫힌 화면을 종료 안내로, 관리자가 점검 모드를 켜면 점검 화면으로 보낸다(관리자 주소 · 게임은 예외). */
function SiteStatusGate() {
  useSiteStatusRedirect();
  return null;
}

export default function App() {
  // 모바일 배치 — 머리띠 · 배경을 모바일판으로 바꾼다. 3D 배경은 휴대폰 GPU · 배터리 몫이라 정지 배경으로
  const isMobile = useIsMobileLayout();
  const { pathname } = useLocation();
  // 관리자 화면은 사이트 장식(3D 배경 · 머리띠) 없이 자기 틀만 그린다. 훅을 다 부른 뒤에 가른다.
  if (isAdminRoute(pathname)) {
    return (
      <RouteErrorBoundary>
        <Suspense fallback={null}>
          <AdminApp />
        </Suspense>
      </RouteErrorBoundary>
    );
  }
  return (
    <>
      {/* 쪽 전환 바깥에 둬야 화면을 옮겨도 3D 배경이 다시 만들어지지 않는다. */}
      {isMobile ? <MobileBackdrop /> : <SiteBackdrop />}
      <ReadProgressBar />
      <SiteStatusGate />
      <WithdrawnNotice />
      {isMobile ? <MobileHeader /> : <HeaderLayer />}
      <VideoModal />
      <GameTransition />
      {/* 모바일에서 연 안내가 창 크기 변경으로 데스크톱이 돼도 닫히지 않게 늘 둔다(열린 것이 없으면 그리지 않는다) */}
      <GameStartGuide />
      <MobilePlayNotice />
      <ServiceEndBanner />
      <PageFrame>
        <Routes>
          <Route path={ROUTES.home} element={<HomePage />} />
          <Route
            path={ROUTES.login}
            element={
              <RedirectIfSession>
                <AuthPage mode="login" />
              </RedirectIfSession>
            }
          />
          <Route path={ROUTES.socialCallback} element={<SocialCallbackPage />} />
          <Route
            path={ROUTES.signup}
            element={
              <RedirectIfSession>
                <AuthPage mode="signup" />
              </RedirectIfSession>
            }
          />
          <Route path={ROUTES.socialOnboarding} element={<SocialOnboardingPage />} />
          {/* 비밀번호 찾기 세 화면(백엔드 계약 password_reset_v0.1) — 새 비밀번호 화면은 코드를 맞혀 받은 증표가 있어야 진행된다 */}
          <Route path={ROUTES.forgotPassword} element={<AuthPage mode="forgotPassword" />} />
          <Route path={ROUTES.verifyCode} element={<AuthPage mode="verifyCode" />} />
          <Route path={ROUTES.resetPassword} element={<AuthPage mode="resetPassword" />} />
          <Route path={ROUTES.about} element={<AboutPage />} />
          <Route path={ROUTES.terms} element={<TermsPage />} />
          <Route path={ROUTES.credits} element={<CreditsPage />} />
          <Route path={ROUTES.support} element={<SupportPage />} />
          <Route path={ROUTES.pricing} element={<PricingPage />} />
          <Route
            path={ROUTES.myPage}
            element={
              <RequireSession>
                <MyPage />
              </RequireSession>
            }
          />
          <Route path={ROUTES.media} element={<MediaPage />} />
          <Route path={ROUTES.search} element={<SearchPage />} />
          <Route path={ROUTES.play} element={<PlayRedirect />} />
          <Route path={ROUTES.forbidden} element={<ErrorPage kind="403" />} />
          <Route path={ROUTES.serverError} element={<ErrorPage kind="500" />} />
          <Route path={ROUTES.maintenance} element={<ErrorPage kind="503" />} />
          <Route path={ROUTES.offline} element={<ErrorPage kind="offline" />} />
          <Route path={ROUTES.serviceEnd} element={<ServiceEndPage />} />
          <Route path="*" element={<ErrorPage kind="404" />} />
        </Routes>
      </PageFrame>
    </>
  );
}

/** 로그인한 사람을 게임으로 보낸다. 플레이 단추로 로그인·가입을 마친 사람도 여기로 온다. 주소로 바로 들어온 비로그인은 로그인으로. */
function PlayRedirect() {
  const navigate = useNavigate();
  // 새 탭으로 /play 를 열면 서버 답이 오기 전엔 로그인 여부를 모른다 — 그때 로그인으로 보내면 로그인된 사람이 로그인 폼을 본다.
  const isChecking = useSessionChecking();

  useEffect(() => {
    if (isChecking) return;
    // 사용자를 구독하지 않고 확인이 끝난 순간 한 번만 읽는다 — launchGame 이 끊긴 세션을 지우며 /login?next=/play 로 보낼 때
    // 여기가 다시 돌아 next 없는 /login 으로 덮어쓰지 않게(복원이 값을 다시 적어도 게임 시작을 두 번 부르지 않는다).
    // replace: 뒤로 가기로 이 중간 자리에 돌아와 다시 튕기지 않게.
    if (getSessionUser()) void launchGame((path) => navigate(path, { replace: true }));
    else navigate(ROUTES.login, { replace: true });
  }, [navigate, isChecking]);

  return <TransitNotice>{isChecking ? SESSION_CHECKING_TEXT : "게임으로 이동하고 있습니다…"}</TransitNotice>;
}

/** 로그인한 사람에게 로그인 · 가입 폼을 보이지 않는다 — 홈(또는 ?next=)으로 보낸다. */
function RedirectIfSession({ children }: { children: ReactNode }) {
  const user = useSessionUser();
  const [searchParams] = useSearchParams();
  if (!user) return children;
  return <Navigate to={safeNextPath(searchParams.get(QUERY.next)) ?? ROUTES.home} replace />;
}

/** 화면을 옮기는 사이에 한 줄만 보여 주는 자리 */
function TransitNotice({ children }: { children: ReactNode }) {
  return <p style={transitNoticeStyle}>{children}</p>;
}

/**
 * 로그인해야 들어가는 화면. 말없이 튕기지 않고 403 화면으로 이유를 알린다. 보안이 아니라 흐름용 잠금이다.
 * 새 탭 · 즐겨찾기로 열면 서버 /me 답이 올 때까지 로그인 여부를 모른다 — 그 사이엔 403 대신 「확인 중」을 보인다.
 */
function RequireSession({ children }: { children: ReactNode }) {
  const user = useSessionUser();
  const isChecking = useSessionChecking();
  if (user) return children;
  if (isChecking) return <TransitNotice>{SESSION_CHECKING_TEXT}</TransitNotice>;
  return <ErrorPage kind="403" />;
}

function ReadProgressBar() {
  const barRef = useReadProgress();
  return <div ref={barRef} className="read-progress-bar" aria-hidden="true" style={{ transform: "scaleX(0)" }} />;
}

/** 주소가 바뀌면 칸을 새로 만들고 맨 위에서 시작한다. */
function PageFrame({ children }: { children: ReactNode }) {
  const { pathname } = useLocation();
  const frameRef = useRef<HTMLDivElement>(null);
  usePauseOffscreen(frameRef, pathname);

  // 그리기 전에 올려야 새 페이지가 이전 스크롤 자리로 한 번 그려졌다 튀지 않는다.
  useLayoutEffect(() => {
    scrollToTopSilently();
    dispatchPageChange();
    document.title = pageTitle(pathname);
  }, [pathname]);

  return (
    <div key={pathname} ref={frameRef} className="page-frame">
      <RouteErrorBoundary>
        <Suspense fallback={null}>{children}</Suspense>
      </RouteErrorBoundary>
    </div>
  );
}

/**
 * 화면 코드를 못 받거나 그리다 터지면 빈 화면 대신 500 화면을 보여 준다.
 * 주소마다 새로 만들어지는 칸 안에 두어, 다른 화면으로 가면 오류 상태가 함께 걷힌다.
 */
class RouteErrorBoundary extends Component<{ children: ReactNode }, { hasError: boolean }> {
  override state = { hasError: false };

  static getDerivedStateFromError() {
    return { hasError: true };
  }

  override componentDidCatch(error: unknown, info: ErrorInfo) {
    console.error(error, info.componentStack);
  }

  override render() {
    return this.state.hasError ? <ErrorPage kind="500" /> : this.props.children;
  }
}

/** root 안의 끝없는 장식 애니메이션이 화면 밖이면 .is-paused 를 붙인다. resetKey 가 바뀌면 다시 건다. */
function usePauseOffscreen(rootRef: RefObject<HTMLElement | null>, resetKey?: unknown): void {
  useEffect(() => {
    const root = rootRef.current;
    if (!root || typeof IntersectionObserver === "undefined") return;
    const visibilityObserver = new IntersectionObserver(
      (entries) => {
        for (const entry of entries) entry.target.classList.toggle("is-paused", !entry.isIntersecting);
      },
      { rootMargin: "200px 0px" },
    );
    const seen = new WeakSet<Element>();
    const scan = () => {
      for (const element of root.querySelectorAll(ANIMATED_SELECTOR)) {
        if (seen.has(element)) continue;
        seen.add(element);
        visibilityObserver.observe(element);
      }
    };
    scan();
    // lazy 화면처럼 늦게 붙는 구간도 잡는다.
    const mutationObserver = new MutationObserver(scan);
    mutationObserver.observe(root, { childList: true, subtree: true });
    return () => {
      visibilityObserver.disconnect();
      mutationObserver.disconnect();
    };
  }, [rootRef, resetKey]);
}

const transitNoticeStyle: CSSProperties = { padding: "160px 24px", textAlign: "center", color: "#8fa0c4" };
