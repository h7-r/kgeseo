import { useEffect, useState, type CSSProperties } from "react";
import { useLocation, useNavigate, useSearchParams } from "react-router-dom";

import ConsentGroup from "@/components/form/ConsentGroup";
import InputLine, { type FieldBinding } from "@/components/form/InputLine";
import { hairlineStyle, inputBoxStyle } from "@/components/form/formStyles";
import SubmitButton, { Honeypot } from "@/components/form/SubmitButton";
import TextField, { LabelRow, PasswordStrength } from "@/components/form/TextField";
import RegionPicker from "@/components/RegionPicker";
import type { TermsTabId } from "@/data/terms";
import {
  BOT_SUSPECTED_MESSAGE,
  describeBlockedSubmit,
  revealAlert,
  SIGNUP_DUPLICATE_CHECKS,
  submitOnEnter,
  useBotGuard,
  useConsents,
  useForm,
  useInputAlert,
  useSubmitLock,
} from "@/hooks/useForm";
import { FONT } from "@/lib/style";
import { suggestEmailTypo, type FieldName } from "@/lib/validation";
import { isMobileLayout } from "@/mobile/layoutMode";
import { SIGNED_UP_STATE } from "@/mobile/signedUpState";
import { QUERY, ROUTES, safeNextPath, withQuery, type RoutePath } from "@/navigation/routes";
import type { AuthMode } from "@/pages/AuthPage";
import { authenticate, signUp } from "@/services/account/authApi";
import { STORAGE_UNAVAILABLE_REASON } from "@/services/account/manageAccount";
import { completeReset, confirmResetCode, requestResetCode } from "@/services/account/passwordApi";
import { holdOnboarding } from "@/services/account/socialAuthApi";
import { TEST_ACCOUNT } from "@/services/account/testAccount";
import {
  clearResetState,
  passwordResetDoneState,
  readPasswordResetDone,
  readResetState,
  rememberResetEmail,
  rememberResetToken,
  resendWaitSeconds,
} from "@/services/passwordReset";
import { endLocalSession, signIn } from "@/services/session";
import { COLOR, GRADIENT, SHADOW, surfaceFillStyle } from "@/styles/tokens";

import { AUTH_FIELDS, AUTH_MODES } from "./authModes";
import CodeBoxes, { VerifiedCode } from "./CodeBoxes";
import SocialLogin from "./SocialLogin";

// 사생활 보호 모드처럼 브라우저 저장소가 막혀 제출 도중 던져졌을 때 보여 준다.
const STORAGE_ERROR_MESSAGE: Record<AuthMode, string> = {
  signup: "가입 중 문제가 생겼습니다. 잠시 후 다시 시도해 주세요.",
  login: STORAGE_UNAVAILABLE_REASON,
  forgotPassword: STORAGE_UNAVAILABLE_REASON,
  verifyCode: STORAGE_UNAVAILABLE_REASON,
  resetPassword: STORAGE_UNAVAILABLE_REASON,
};

interface AuthFormProps {
  mode: AuthMode;
  /** 동의 줄의 약관 링크. 인증 화면이 아래 약관 칸을 그 탭으로 바꾸고 스크롤한다. */
  onShowTerms: (tab: TermsTabId) => void;
}

/** 인증 카드. 디자인에서 모드 다섯 개짜리 한 컴포넌트라 바탕·단추·하단 링크를 한 벌로 둔다. */
export default function AuthForm({ mode, onShowTerms }: AuthFormProps) {
  const config = AUTH_MODES[mode];
  const navigate = useNavigate();
  const location = useLocation();
  const [searchParams] = useSearchParams();
  // 비밀번호 찾기를 막 마치고 왔으면 로그인 카드 위에 한 번 알린다
  const afterReset = mode === "login" ? readPasswordResetDone(location.state) : null;
  // 막혔던 화면으로 돌아가기. 사이트 안 주소만 받는다 — 아니면 열린 리다이렉트가 된다.
  const returnTo = safeNextPath(searchParams.get(QUERY.next));
  // 재설정 2·3단계는 1단계에서 적은 이메일을 이어받는다.
  const carriedEmail = mode === "verifyCode" || mode === "resetPassword" ? readResetState()?.email : "";

  // 시연용 테스트 계정은 미리 채워만 둔다. 로그인은 사람이 누른다. 개발 서버에서 VITE_TEST_ACCOUNT=on 일 때만이다.
  const form = useForm({
    fields: AUTH_FIELDS[mode],
    isLogin: mode === "login",
    asyncChecks: mode === "signup" ? SIGNUP_DUPLICATE_CHECKS : {},
    initialValues: carriedEmail
      ? { email: carriedEmail }
      : afterReset?.email
        ? { email: afterReset.email }
        : mode === "login" && TEST_ACCOUNT
          ? { email: TEST_ACCOUNT.email, password: TEST_ACCOUNT.password }
          : null,
  });
  const { values } = form;

  const consent = useConsents();
  const bot = useBotGuard();
  // 서버 응답을 기다리는 동안 두 번 눌리지 않게 잠근다.
  const { isSubmitting, run: runSubmit } = useSubmitLock();
  // 로그인은 실패하면 비밀번호를 비우므로 입력이 바뀌어도 안내를 남긴다.
  const [alertMessage, setAlertMessage] = useInputAlert(mode === "signup" ? [values, consent.consents] : []);
  // 서버가 틀렸다고 한 인증코드. 칸을 고치면 값이 달라져 빨강이 저절로 풀린다
  const [rejectedCode, setRejectedCode] = useState("");

  const handleSubmit = () =>
    runSubmit(async () => {
      consent.markSubmitted();
      setAlertMessage("");
      try {
        const fieldErrors = await form.validateAll();
        const hasConsentPassed = mode !== "signup" || consent.check();
        if (Object.keys(fieldErrors).length > 0 || !hasConsentPassed) {
          if (mode === "signup") {
            setAlertMessage(describeBlockedSubmit("회원가입", fieldErrors, consent.problem));
          } else if (mode === "login") {
            setAlertMessage(describeBlockedSubmit("로그인", fieldErrors));
          }
          focusFirstInvalidField();
          return;
        }

        const email = (values.email ?? "").trim();
        if (mode === "signup") {
          if (bot.isLikelyBot()) {
            setAlertMessage(BOT_SUSPECTED_MESSAGE);
            return;
          }
          const result = await signUp({
            email,
            password: values.password ?? "",
            nickname: values.nickname,
            region: values.region,
            consents: consent.consents,
          });
          if (!result.ok) {
            // 「이미 가입된 이메일」처럼 칸이 분명하면 그 칸 옆에도 띄운다 — 아래 안내만 보고 어느 칸인지 찾게 하지 않는다
            if (result.field) form.setRemoteError(result.field, result.reason);
            setAlertMessage(result.reason);
            focusFirstInvalidField();
            return;
          }
          form.clearFields(["password", "passwordConfirm"]);
          signIn(result.user);
        } else if (mode === "login") {
          const result = await authenticate(email, values.password ?? "");
          // 결과와 무관하게 비밀번호는 남기지 않는다. 비운 칸의 「입력해 주세요」는 clearFields 가 감춰 아래 사유와 겹치지 않는다.
          form.clearFields(["password"]);
          if (!result.ok) {
            setAlertMessage(result.reason);
            return;
          }
          signIn(result.user);
        } else if (mode === "forgotPassword") {
          // 가입 안 된 메일이어도 서버는 같은 답을 한다 — 화면도 똑같이 다음 단계로 간다.
          const result = await requestResetCode(email);
          if (!result.ok) {
            if (result.field) form.setRemoteError(result.field, result.reason);
            setAlertMessage(result.reason);
            return;
          }
          rememberResetEmail(email);
        } else if (mode === "verifyCode") {
          const result = await confirmResetCode(email, values.code ?? "");
          if (!result.ok) {
            if (result.field === "code") setRejectedCode(values.code ?? "");
            setAlertMessage(result.reason);
            return;
          }
          rememberResetToken(email, result.resetToken);
        } else {
          // 주소를 직접 쳐서 인증 단계를 건너뛰지 못하게 한다 — 증표는 코드를 맞혀야만 생긴다.
          const token = readResetState()?.resetToken;
          if (!token) {
            setAlertMessage("인증이 끝나지 않았거나 시간이 지났습니다. 비밀번호 찾기부터 다시 해 주세요.");
            return;
          }
          const result = await completeReset(token, values.newPassword ?? "");
          if (!result.ok) {
            if (result.expired) clearResetState();
            if (result.field) form.setRemoteError(result.field, result.reason);
            setAlertMessage(result.reason);
            return;
          }
          const resetEmail = readResetState()?.email ?? "";
          clearResetState();
          // 서버가 이 계정의 모든 세션을 끊었다 — 로그인한 채 찾기를 했어도 화면을 로그아웃으로 맞춘다.
          // 그러지 않으면 로그인 화면이 「이미 로그인」으로 홈에 튕겨 아래 안내가 안 보인다
          endLocalSession();
          form.clearFields(["newPassword", "passwordConfirm"]);
          // 로그인 화면에서 새 비밀번호로 다시 들어오게 안내한다
          navigate(config.next, { state: passwordResetDoneState(resetEmail) });
          return;
        }
        // 휴대폰에서 가입을 막 마쳤으면 게임으로 바로 넘기지 않고 웹(홈)에 둔다 — 가로로 돌리고 「게임 시작」을 직접 누르게
        if (mode === "signup" && returnTo === ROUTES.play && isMobileLayout()) {
          navigate(ROUTES.home, { replace: true, state: SIGNED_UP_STATE });
          return;
        }
        navigate((mode === "login" || mode === "signup") && returnTo ? returnTo : config.next);
      } catch {
        setAlertMessage(STORAGE_ERROR_MESSAGE[mode]);
      }
    });

  // 로그인 ↔ 회원가입을 오가도 ?next= 를 들고 가야 가입을 마친 뒤 원래 가려던 곳으로 이어진다.
  const goTo = (route: RoutePath) => {
    const carriesNext = route === ROUTES.login || route === ROUTES.signup;
    navigate(returnTo && carriesNext ? withQuery(route, { [QUERY.next]: returnTo }) : route);
  };

  const bind = (name: FieldName): FieldBinding => ({ ...form.fieldProps(name), onEnter: submitOnEnter(handleSubmit) });
  const typo = mode !== "resetPassword" ? suggestEmailTypo(values.email) : "";
  const regionProps = form.fieldProps("region");

  return (
    <div
      style={{
        ...cardStyle,
        paddingBottom: `${config.paddingBottom}px`,
        // 내용이 넘칠 때 잘리지 않게 높이 대신 최소 높이로 둔다.
        ...(config.minHeight ? { minHeight: `${config.minHeight}px` } : {}),
        ...(config.hasOuterShadow ? outerShadowStyle : innerShadowStyle),
      }}
    >
      <div style={{ display: "flex", flexDirection: "column", gap: "8px", paddingBottom: "16px", width: "100%" }}>
        <h1 style={titleStyle}>{config.title}</h1>
        <div style={subtitleStyle}>{config.subtitle}</div>
      </div>

      <div style={{ display: "flex", flexDirection: "column", gap: "14px", width: "100%" }}>
        {mode === "signup" && (
          <div style={{ display: "flex", gap: "12px", width: "100%" }}>
            <TextField
              variant="card"
              label="닉네임"
              placeholder="이름"
              shouldGrow
              autoFocus
              autoComplete="nickname"
              {...bind("nickname")}
            />
            <div style={{ display: "flex", flexDirection: "column", gap: "9px", flex: "1 0 0", minWidth: 0 }}>
              <LabelRow label="지역" name="region" error={regionProps.error} />
              <RegionPicker
                value={values.region ?? ""}
                onSelect={(region) => form.setField("region", region)}
                onBlur={regionProps.onBlur}
                error={regionProps.error}
                isValid={regionProps.isValid}
                fieldStyle={{ ...inputBoxStyle.card, paddingRight: 0 }}
              />
            </div>
          </div>
        )}

        {/* 재설정 마지막 단계에서는 이미 지나간 칸이라 흐리게 */}
        <TextField
          variant="card"
          label="이메일"
          placeholder="explorer@escape.kr"
          isDimmed={mode === "resetPassword"}
          autoComplete={mode === "login" ? "username" : "email"}
          autoFocus={mode === "login" || mode === "forgotPassword" || mode === "verifyCode"}
          inputMode="email"
          typo={typo}
          onFixTypo={() => form.setField("email", typo.replace(/^혹시 | 인가요\?$/g, ""))}
          {...bind("email")}
        />

        {/* 로그인은 맞나 틀리나만 보므로 가입 규칙 목록을 보이지 않는다. */}
        {mode === "login" && (
          <TextField
            variant="card"
            label="비밀번호"
            placeholder="비밀번호 입력"
            type="password"
            autoComplete="current-password"
            shouldHideRules
            {...bind("password")}
          />
        )}

        {mode === "signup" && (
          <>
            <div style={{ display: "flex", flexDirection: "column", gap: "9px", width: "100%" }}>
              <LabelRow label="비밀번호" name="password" error={form.fieldProps("password").error} />
              <InputLine
                variant="card"
                placeholder="8자 이상"
                type="password"
                autoComplete="new-password"
                {...bind("password")}
              />
              <PasswordStrength password={values.password} />
            </div>
            <TextField
              variant="card"
              label="비밀번호 확인"
              placeholder="비밀번호 재입력"
              type="password"
              autoComplete="new-password"
              {...bind("passwordConfirm")}
            />
          </>
        )}

        {mode === "verifyCode" && (
          <>
            <CodeBoxes {...bind("code")} isRejected={Boolean(rejectedCode) && values.code === rejectedCode} />
            <ResendCode email={values.email ?? ""} />
          </>
        )}

        {mode === "resetPassword" && (
          <>
            <VerifiedCode />
            <TextField
              variant="card"
              label="새 비밀번호"
              placeholder="8자 이상"
              type="password"
              autoFocus
              autoComplete="new-password"
              {...bind("newPassword")}
            />
            <TextField
              variant="card"
              label="새 비밀번호 확인"
              placeholder="비밀번호 재입력"
              type="password"
              autoComplete="new-password"
              {...bind("passwordConfirm")}
            />
          </>
        )}
      </div>

      {mode === "signup" && (
        <ConsentGroup
          variant="card"
          consents={consent.consents}
          isAllAgreed={consent.isAllAgreed}
          error={consent.error}
          onChange={consent.update}
          onShowTerms={onShowTerms}
        />
      )}

      {mode === "signup" && <Honeypot value={bot.honeypot} onChange={bot.setHoneypot} />}

      <div style={{ paddingTop: "24px", width: "100%", display: "flex", flexDirection: "column", gap: "14px" }}>
        {afterReset && !alertMessage && (
          <div style={successNoteStyle} role="status">
            새 비밀번호로 바꿨습니다. 보안을 위해 모든 기기에서 로그아웃했으니 새 비밀번호로 로그인해 주세요.
          </div>
        )}
        {alertMessage && (
          <div ref={revealAlert} style={alertStyle} role="alert">
            {alertMessage}
          </div>
        )}
        <SubmitButton
          label={isSubmitting ? "확인하는 중…" : config.submitLabel}
          isBusy={isSubmitting}
          onClick={handleSubmit}
          style={submitButtonStyle}
          labelStyle={submitLabelStyle}
        />
      </div>

      {(mode === "login" || mode === "signup") && (
        <>
          <div style={{ padding: "12px 0 4px", width: "100%" }}>
            <div style={{ display: "flex", gap: "12px", alignItems: "center", width: "100%" }}>
              <div style={hairlineStyle} />
              <span style={{ fontFamily: FONT.mono, fontSize: "16px", color: COLOR.textSubtle, whiteSpace: "nowrap" }}>
                {mode === "login" ? "간편 로그인" : "간편 가입"}
              </span>
              <div style={hairlineStyle} />
            </div>
          </div>
          <SocialLogin
            onSignedIn={(user) => {
              signIn(user);
              navigate(returnTo || config.next);
            }}
            onOnboardingRequired={(onboarding) => {
              // 증표는 메모리로만 넘긴다. 가입을 마치면 원래 가려던 곳으로 간다.
              holdOnboarding(onboarding, returnTo);
              navigate(ROUTES.socialOnboarding);
            }}
            returnTo={returnTo}
          />
        </>
      )}

      {/* 화면끼리 이어지는 자리. 회원가입 화면의 「로그인」만 Regular 이다(디자인 그대로). */}
      <div className="auth-form-footer" style={footerStyle}>
        {mode === "login" && (
          <>
            <span style={footerPromptStyle}>아직 계정이 없으신가요?</span>
            <AuthLink label="회원가입" onClick={() => goTo(ROUTES.signup)} />
            <span style={footerPromptStyle}>&nbsp;·&nbsp;</span>
            <AuthLink label="비밀번호 찾기" onClick={() => goTo(ROUTES.forgotPassword)} />
          </>
        )}
        {mode === "signup" && (
          <>
            <span style={footerPromptStyle}>이미 계정이 있으신가요?</span>
            <AuthLink label="로그인" isBold={false} onClick={() => goTo(ROUTES.login)} />
            <span style={footerPromptStyle}>&nbsp;·&nbsp;</span>
            <AuthLink label="비밀번호 찾기" onClick={() => goTo(ROUTES.forgotPassword)} />
          </>
        )}
        {(mode === "forgotPassword" || mode === "verifyCode" || mode === "resetPassword") && (
          <>
            <span style={footerPromptStyle}>비밀번호가 기억나셨나요?</span>
            <AuthLink label="로그인" onClick={() => goTo(ROUTES.login)} />
          </>
        )}
      </div>
    </div>
  );
}

/** 막힌 제출 뒤 첫 틀린 칸(aria-invalid)에 커서를 둔다. 칸 오류 표시가 렌더된 다음 프레임에 */
function focusFirstInvalidField() {
  requestAnimationFrame(() => {
    document.querySelector<HTMLInputElement>('input[aria-invalid="true"]')?.focus();
  });
}

function AuthLink({ label, isBold = true, onClick }: { label: string; isBold?: boolean; onClick: () => void }) {
  return (
    <button
      type="button"
      className="text-link"
      style={{ ...accentLinkStyle, fontWeight: isBold ? 700 : 400, cursor: "pointer" }}
      onClick={onClick}
    >
      {label}
    </button>
  );
}

/**
 * 코드 입력 칸 아래 — 메일이 안 왔을 때 다시 받기. 서버도 같은 회원에게 60초에 한 번만 보내므로 화면도 그만큼 기다리게 한다.
 * 가입 안 된 이메일이어도 똑같이 「보냈습니다」라고 한다(서버 답이 같다).
 */
function ResendCode({ email }: { email: string }) {
  // 앞 화면에서 막 보냈으면 그만큼 기다린 채로 시작한다
  const [waitSeconds, setWaitSeconds] = useState(() => resendWaitSeconds(email || readResetState()?.email || ""));
  const [note, setNote] = useState("");
  const [isSending, setIsSending] = useState(false);

  useEffect(() => {
    if (waitSeconds <= 0) return;
    const timer = window.setTimeout(() => setWaitSeconds((seconds) => seconds - 1), 1000);
    return () => window.clearTimeout(timer);
  }, [waitSeconds]);

  const handleResend = async () => {
    const targetEmail = email.trim() || readResetState()?.email || "";
    if (!targetEmail || isSending || waitSeconds > 0) return;
    setIsSending(true);
    const result = await requestResetCode(targetEmail);
    setIsSending(false);
    if (!result.ok) {
      setNote(result.reason);
      return;
    }
    rememberResetEmail(targetEmail);
    // 서버는 60초 · 시간당 한도에 걸리면 같은 답을 하고 메일만 안 보낸다 — 「보냈습니다」라고 단정하지 않는다
    setNote("가입된 이메일이면 새 인증코드를 보냈습니다. 새 코드가 오면 앞서 받은 코드는 쓸 수 없습니다.");
    setWaitSeconds(resendWaitSeconds(targetEmail));
  };

  return (
    <div style={resendBoxStyle} role="note">
      <span>{note || "메일이 오지 않았다면 스팸함을 확인해 주세요. 코드는 15분 동안 쓸 수 있습니다."}</span>
      <button type="button" style={resendButtonStyle} onClick={handleResend} disabled={isSending || waitSeconds > 0}>
        {waitSeconds > 0 ? `${waitSeconds}초 뒤 다시 받기` : isSending ? "보내는 중…" : "코드 다시 받기"}
      </button>
    </div>
  );
}

const cardStyle: CSSProperties = {
  width: "593px",
  padding: "48px 24px 0",
  borderRadius: "16px",
  ...surfaceFillStyle,
  backdropFilter: "blur(12px)",
  WebkitBackdropFilter: "blur(12px)",
  display: "flex",
  flexDirection: "column",
  gap: "20px",
  alignItems: "flex-start",
  boxSizing: "border-box",
};

const outerShadowStyle: CSSProperties = { filter: "drop-shadow(0px 8px 16px rgba(47,62,112,0.13))" };

const innerShadowStyle: CSSProperties = { overflow: "hidden", boxShadow: "0px 8px 32px 0px rgba(47,62,112,0.13)" };

/** 화면 제목 — 쪽마다 h1 하나(보조 기술 · 검사용). h1 기본 여백은 없앤다 */
const titleStyle: CSSProperties = {
  margin: 0,
  fontFamily: FONT.display,
  fontWeight: 700,
  fontSize: "36px",
  color: COLOR.textBright,
  width: "100%",
};

const subtitleStyle: CSSProperties = {
  fontFamily: FONT.body,
  fontWeight: 400,
  fontSize: "18px",
  color: COLOR.textMuted,
  width: "100%",
};

const resendBoxStyle: CSSProperties = {
  display: "flex",
  alignItems: "center",
  justifyContent: "space-between",
  flexWrap: "wrap",
  gap: "8px 12px",
  padding: "12px 16px",
  borderRadius: "10px",
  border: "1px solid rgba(111,134,191,0.35)",
  background: "rgba(8,22,61,0.45)",
  fontFamily: FONT.mono,
  fontSize: "14px",
  lineHeight: 1.5,
  color: COLOR.textMuted,
};

const resendButtonStyle: CSSProperties = {
  flexShrink: 0,
  padding: 0,
  border: "none",
  background: "none",
  fontFamily: FONT.mono,
  fontSize: "14px",
  fontWeight: 700,
  color: "#9fb4ea",
  textDecoration: "underline",
  textUnderlineOffset: "3px",
  cursor: "pointer",
};

const successNoteStyle: CSSProperties = {
  fontSize: "16px",
  lineHeight: 1.5,
  color: COLOR.success,
  padding: "10px 14px",
  borderRadius: "10px",
  background: "rgba(74,222,128,0.08)",
  border: "1px solid rgba(74,222,128,0.3)",
};

// 칸 하나가 아니라 폼 전체에 걸린 문제(「이메일 또는 비밀번호가 올바르지 않습니다」)를 보여 준다.
const alertStyle: CSSProperties = {
  whiteSpace: "pre-line",
  // 위에 고정된 머리글에 가리지 않게
  scrollMarginTop: "120px",
  fontFamily: "inherit",
  fontSize: "16px",
  lineHeight: 1.5,
  color: COLOR.danger,
  padding: "10px 14px",
  borderRadius: "10px",
  background: "rgba(248,113,113,0.08)",
  border: "1px solid rgba(248,113,113,0.3)",
};

const submitButtonStyle: CSSProperties = {
  position: "relative",
  width: "100%",
  padding: "15px 24px",
  borderRadius: "100px",
  overflow: "hidden",
  display: "flex",
  alignItems: "center",
  justifyContent: "center",
  boxSizing: "border-box",
  backgroundImage: GRADIENT.navyButton("166.833deg"),
  boxShadow: SHADOW.pillGlowWide,
};

const submitLabelStyle: CSSProperties = {
  fontFamily: FONT.mono,
  fontWeight: 700,
  fontSize: "16px",
  color: COLOR.white,
  textTransform: "uppercase",
  whiteSpace: "nowrap",
};

const footerStyle: CSSProperties = {
  display: "flex",
  gap: "10px",
  alignItems: "center",
  justifyContent: "center",
  width: "100%",
  fontSize: "16px",
  whiteSpace: "nowrap",
};

const footerPromptStyle: CSSProperties = { fontFamily: FONT.mono, fontWeight: 400, color: COLOR.textSubtle };

const accentLinkStyle: CSSProperties = { fontFamily: FONT.mono, color: COLOR.accent };
