import { useEffect, useState, type CSSProperties } from "react";

import ConsentGroup from "@/components/form/ConsentGroup";
import type { FormVariant } from "@/components/form/formStyles";
import SubmitButton, { Honeypot } from "@/components/form/SubmitButton";
import TextField from "@/components/form/TextField";
import type { TermsTabId } from "@/data/terms";
import {
  BOT_SUSPECTED_MESSAGE,
  describeBlockedSubmit,
  revealAlert,
  submitOnEnter,
  useBotGuard,
  useConsents,
  useInputAlert,
  useSubmitLock,
} from "@/hooks/useForm";
import { checkNickname } from "@/lib/nicknamePolicy";
import { FONT } from "@/lib/style";
import { MAX_LENGTH, normalizeInput } from "@/lib/validation";
import {
  BackendAuthError,
  ONBOARDING_RESTART_MESSAGE,
  SOCIAL_PROVIDER_LABEL,
  clearOnboarding,
  completeSocialOnboarding,
  onboardingFailure,
  type OnboardingRequired,
} from "@/services/account/socialAuthApi";
import type { SessionUser } from "@/services/session";
import { COLOR, GRADIENT, SHADOW } from "@/styles/tokens";

const MS_PER_MINUTE = 60_000;

interface SocialOnboardingFormProps {
  onboarding: OnboardingRequired;
  /** 인증 카드("card")와 홈 오른쪽 패널("home")이 같은 내용을 쓴다. */
  variant: FormVariant;
  onShowTerms?: (tab: TermsTabId) => void;
  /** 가입을 마친 사용자 */
  onDone: (user: SessionUser) => void;
  /** 증표가 끝나 소셜 로그인부터 다시 해야 할 때 보여 줄 글 */
  onEnded: (message: string) => void;
}

/** 처음 온 소셜 계정의 가입 마무리 내용. 틀은 놓이는 자리가 맡는다. */
export default function SocialOnboardingForm({
  onboarding,
  variant,
  onShowTerms,
  onDone,
  onEnded,
}: SocialOnboardingFormProps) {
  // 안내에 쓰는 남은 분. 화면을 열 때 한 번만 센다 — 끝나는 순간은 아래 타이머가 따로 잡는다.
  const [minutesLeft] = useState(() => Math.max(1, Math.ceil((onboarding.expiresAt - Date.now()) / MS_PER_MINUTE)));
  const [nickname, setNickname] = useState(onboarding.suggestedNickname);
  const [isNicknameTouched, setIsNicknameTouched] = useState(false);
  const [serverNicknameError, setServerNicknameError] = useState("");
  const [isSubmitted, setIsSubmitted] = useState(false);
  const consent = useConsents();
  const [alertMessage, setAlertMessage] = useInputAlert([nickname, consent.consents]);
  const bot = useBotGuard();
  const { isSubmitting, run: runSubmit } = useSubmitLock();

  const endOnboarding = (message: string) => {
    clearOnboarding();
    onEnded(message);
  };

  // 증표가 끝나는 순간 화면도 끝낸다. 늦게 눌러 서버에서 거절당하기 전에 알려 준다.
  useEffect(() => {
    const timer = window.setTimeout(
      () => {
        clearOnboarding();
        onEnded(ONBOARDING_RESTART_MESSAGE);
      },
      Math.max(0, onboarding.expiresAt - Date.now()),
    );
    return () => window.clearTimeout(timer);
  }, [onboarding, onEnded]);

  // 회원가입과 같은 규칙(형식·예약어·금칙어). 쓸 수 있는지(중복)는 서버만 안다.
  const formatError = checkNickname(nickname);
  const isNicknameShown = isNicknameTouched || isSubmitted;
  const nicknameError = isNicknameShown ? formatError || serverNicknameError : "";

  const handleSubmit = () =>
    runSubmit(async () => {
      consent.markSubmitted();
      setIsSubmitted(true);
      setAlertMessage("");
      const hasConsentPassed = consent.check();
      if (formatError || !hasConsentPassed) {
        const fieldErrors = formatError ? { nickname: formatError } : {};
        setAlertMessage(describeBlockedSubmit("회원가입", fieldErrors, consent.problem));
        return;
      }
      if (bot.isLikelyBot()) {
        setAlertMessage(BOT_SUSPECTED_MESSAGE);
        return;
      }
      if (Date.now() >= onboarding.expiresAt) {
        endOnboarding(ONBOARDING_RESTART_MESSAGE);
        return;
      }
      try {
        const user = await completeSocialOnboarding(onboarding, nickname.normalize("NFKC").trim(), consent.consents);
        clearOnboarding();
        onDone(user);
      } catch (error) {
        const failure = onboardingFailure(error instanceof BackendAuthError ? error : new BackendAuthError(null));
        if (failure.action === "restart") endOnboarding(failure.message);
        // 닉네임 문제는 증표를 그대로 두고 같은 화면에서 다시 고르게 한다.
        else if (failure.action === "nickname") setServerNicknameError(failure.message);
        else setAlertMessage(failure.message);
      }
    });

  return (
    <div style={rootStyle}>
      <div style={{ display: "flex", flexDirection: "column", gap: "8px", width: "100%" }}>
        <h1 style={titleStyle}>가입 마무리</h1>
        <p style={subtitleStyle}>
          {SOCIAL_PROVIDER_LABEL[onboarding.provider]} 계정으로 처음 오셨네요.
          <br />
          닉네임을 정하고 약관에 동의하면 가입이 끝납니다.
        </p>
        <p style={noticeStyle}>({minutesLeft}분 안에 마쳐 주세요. 시간이 지나면 소셜 로그인부터 다시 해야 합니다.)</p>
      </div>

      <TextField
        variant={variant}
        label="닉네임"
        placeholder="이름"
        autoComplete="nickname"
        name="nickname"
        value={nickname}
        maxLength={MAX_LENGTH.nickname}
        onChange={(event) => {
          setNickname(normalizeInput(event.target.value).slice(0, MAX_LENGTH.nickname));
          setServerNicknameError("");
        }}
        onBlur={() => {
          if (nickname) setIsNicknameTouched(true);
        }}
        onEnter={submitOnEnter(handleSubmit)}
        error={nicknameError}
        isValid={isNicknameShown && !formatError && !serverNicknameError}
        isChecking={false}
      />

      {/* 동의와 단추를 한 덩이로 맨 아래에 붙인다. 카드에서는 위아래 여백이 같아진다. */}
      <div style={bottomStyle}>
        <ConsentGroup
          variant={variant}
          consents={consent.consents}
          isAllAgreed={consent.isAllAgreed}
          error={consent.error}
          onChange={consent.update}
          onShowTerms={onShowTerms}
        />
        <Honeypot value={bot.honeypot} onChange={bot.setHoneypot} />
        <div style={{ display: "flex", flexDirection: "column", gap: "14px" }}>
          {alertMessage && (
            <div ref={revealAlert} style={alertStyle} role="alert">
              {alertMessage}
            </div>
          )}
          <SubmitButton
            label={isSubmitting ? "확인하는 중…" : "가입 완료"}
            isBusy={isSubmitting}
            onClick={handleSubmit}
            style={submitButtonStyle}
            labelStyle={submitLabelStyle}
          />
        </div>
      </div>
    </div>
  );
}

const rootStyle: CSSProperties = {
  flex: 1,
  width: "100%",
  display: "flex",
  flexDirection: "column",
  gap: "20px",
};

const bottomStyle: CSSProperties = {
  width: "100%",
  display: "flex",
  flexDirection: "column",
  gap: "24px",
  marginTop: "auto",
  paddingTop: "16px",
};

const titleStyle: CSSProperties = {
  margin: "0 0 12px",
  fontFamily: FONT.display,
  fontWeight: 700,
  fontSize: "36px",
  color: COLOR.textBright,
};

const subtitleStyle: CSSProperties = {
  margin: 0,
  fontFamily: FONT.body,
  fontSize: "18px",
  lineHeight: 1.6,
  color: COLOR.textMuted,
};

const noticeStyle: CSSProperties = {
  margin: 0,
  fontFamily: FONT.mono,
  fontSize: "14px",
  color: COLOR.danger,
};

const alertStyle: CSSProperties = {
  whiteSpace: "pre-line",
  // 위에 고정된 머리글에 가리지 않게
  scrollMarginTop: "120px",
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
