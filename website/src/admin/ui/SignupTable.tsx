import { Link } from "react-router-dom";

import type { StatsMembers } from "../api/stats";
import { formatDateTime, maskEmail } from "../lib/format";
import { stageLabel } from "../lib/gameStage";
import { ADMIN_PATHS } from "../paths";

import DataTable from "./DataTable";

/** 가입자 표. isCompact = 반폭 카드용. 날짜는 카드 제목에 있으니 시각만 적고 고정 열을 좁혀 닉네임 · 이메일이 잘리지 않게 한다 */
export default function SignupTable({
  rows,
  emptyText,
  isCompact = false,
}: {
  rows: StatsMembers["recent_signups"];
  emptyText: string;
  isCompact?: boolean;
}) {
  return (
    <DataTable
      caption="가입자"
      rows={rows}
      rowKey={(row) => row.user_id}
      emptyText={emptyText}
      minWidth={0}
      columns={[
        {
          key: "nickname",
          header: "닉네임",
          truncate: (row) => row.nickname,
          render: (row) => <Link to={ADMIN_PATHS.userDetail(row.user_id)}>{row.nickname}</Link>,
        },
        {
          key: "email",
          header: "이메일",
          mono: true,
          truncate: (row) => maskEmail(row.email),
          render: (row) => maskEmail(row.email),
        },
        {
          key: "region",
          header: "지역",
          width: isCompact ? "72px" : "96px",
          render: (row) => row.region ?? <span className="adm-muted">—</span>,
        },
        {
          key: "joined",
          header: isCompact ? "시각" : "가입 시각",
          mono: true,
          width: isCompact ? "72px" : "168px",
          render: (row) => (isCompact ? formatDateTime(row.created_at).slice(11) : formatDateTime(row.created_at)),
        },
        {
          key: "stage",
          header: "진행 단계",
          width: isCompact ? "96px" : "120px",
          render: (row) => stageLabel(row.stage),
        },
      ]}
    />
  );
}
