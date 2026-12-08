import { formatDateTime } from "../lib/format";
import { ESTIMATE_NOTE, recentLogin } from "../lib/memberSearch";

import Badge from "./Badge";

/** 최근 로그인 한 칸. 실제 로그인 시각 → 없으면 세션 시작 시각에 「추정」 → 둘 다 없으면 기록 없음. 목록과 상세가 같이 쓴다. */
export default function RecentLoginValue({ user }: { user: Parameters<typeof recentLogin>[0] }) {
  const login = recentLogin(user);
  if (!login) return <span className="adm-muted">기록 없음</span>;
  return (
    <span title={login.isEstimate ? ESTIMATE_NOTE : undefined}>
      {formatDateTime(login.at)}
      {login.isEstimate && (
        <span className="adm-stamp">
          <Badge tone="gray">추정</Badge>
        </span>
      )}
    </span>
  );
}
