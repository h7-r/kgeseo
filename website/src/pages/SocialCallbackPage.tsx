import { useEffect, useState, type CSSProperties } from "react";
import { useNavigate, useSearchParams } from "react-router-dom";

import { FONT } from "@/lib/style";
import { isMobileLayout } from "@/mobile/layoutMode";
import { ROUTES } from "@/navigation/routes";
import { signInWithNaverCallback } from "@/services/account/naverAuth";
import { holdOnboarding } from "@/services/account/socialAuthApi";
import { signIn } from "@/services/session";

const CHECKING_MESSAGE = "네이버 로그인을 확인하는 중…";

/**
 * 네이버 인가 화면에서 돌아오는 자리. 기존 회원은 로그인하고 떠나기 전에 남긴 곳(없으면 홈)으로,
 * 처음 온 계정은 가입 화면으로 간다. 가입을 마치면 같은 곳으로 간다.
 */
export default function SocialCallbackPage() {
  const [searchParams] = useSearchParams();
  const navigate = useNavigate();
  const [message, setMessage] = useState(CHECKING_MESSAGE);

  useEffect(() => {
    let isAlive = true;
    signInWithNaverCallback(searchParams)
      .then(({ result, returnTo }) => {
        if (!isAlive) return;
        if (result.kind === "signedIn") {
          signIn(result.user);
          navigate(returnTo ?? ROUTES.home, { replace: true });
          return;
        }
        // replace: 뒤로 가기로 code·state 가 남은 콜백 주소에 돌아오지 않게. 증표는 메모리로만 넘긴다.
        holdOnboarding(result.onboarding, returnTo);
        // 홈에서 시작했으면 홈 패널이 그 자리에서 이어받는다. 모바일 홈에는 그 패널이 없어 전용 가입 마무리로 간다.
        navigate(returnTo === ROUTES.home && !isMobileLayout() ? ROUTES.home : ROUTES.socialOnboarding, {
          replace: true,
        });
      })
      .catch((error: unknown) => {
        if (!isAlive) return;
        setMessage((error instanceof Error && error.message) || "네이버 로그인에 실패했습니다.");
      });
    return () => {
      isAlive = false;
    };
  }, [searchParams, navigate]);

  return (
    <main style={frameStyle}>
      <section style={boxStyle}>
        <h1 style={titleStyle}>로그인</h1>
        <p style={bodyStyle}>{message}</p>
        {message !== CHECKING_MESSAGE && (
          <button type="button" style={buttonStyle} onClick={() => navigate(ROUTES.login, { replace: true })}>
            로그인으로 돌아가기
          </button>
        )}
      </section>
    </main>
  );
}

const frameStyle: CSSProperties = {
  // 모바일 정지 배경(fixed z 0) 위 층 — 위치 지정 없는 글은 그 아래에 깔린다
  position: "relative",
  zIndex: 1,
  minHeight: "70vh",
  display: "grid",
  placeItems: "center",
  padding: "140px 24px 80px",
  boxSizing: "border-box",
};

const boxStyle: CSSProperties = {
  width: "min(460px, 100%)",
  display: "flex",
  flexDirection: "column",
  alignItems: "center",
  gap: "18px",
  textAlign: "center",
};

const titleStyle: CSSProperties = {
  margin: 0,
  fontFamily: FONT.display,
  fontSize: "34px",
  color: "#f1f1fc",
};

const bodyStyle: CSSProperties = {
  margin: 0,
  fontFamily: FONT.body,
  fontSize: "18px",
  lineHeight: 1.6,
  color: "#96a3b6",
};

const buttonStyle: CSSProperties = {
  border: "1px solid rgba(111,134,191,0.55)",
  borderRadius: "999px",
  padding: "12px 20px",
  background: "rgba(50,82,150,0.14)",
  color: "#f1f1fc",
  fontFamily: FONT.mono,
  fontSize: "15px",
  cursor: "pointer",
};
