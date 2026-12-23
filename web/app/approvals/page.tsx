"use client";

import Link from "next/link";
import { Approvals, objectiveUrl } from "@/components/blocks";
import { useOverview } from "@/components/Shell";
import { Empty, Section, StateBadge, Time } from "@/components/ui";
import { useApi } from "@/lib/api";
import { label } from "@/lib/text";
import type { Approval } from "@/lib/types";
import { t } from "@/strings/ru";

export default function ApprovalsPage() {
  const { data: state } = useOverview();
  const { data: approved } = useApi<Approval[]>("/api/approvals?state=approved");
  const { data: rejected } = useApi<Approval[]>("/api/approvals?state=rejected");
  const decided = [...(approved ?? []), ...(rejected ?? [])].sort((a, b) =>
    (b.decided_at ?? "").localeCompare(a.decided_at ?? ""),
  );
  return (
    <div className="page">
      <header>
        <h1>{t.shell.approvals}</h1>
      </header>
      {state?.approvals.length ? (
        <Approvals list={state.approvals} pools={state.pools} />
      ) : (
        <Empty>{t.approval.empty}</Empty>
      )}
      <Section title={t.approval.decided}>
        {decided.length === 0 ? (
          <Empty>{t.approval.noneDecided}</Empty>
        ) : (
          <div className="scroll">
            <table className="table">
              <tbody>
                {decided.map((a) => (
                  <tr key={a.id}>
                    <td>
                      <StateBadge section="approval_state" code={a.state} />
                    </td>
                    <td>{label("approval", a.kind)}</td>
                    <td>
                      {a.objective_id && (
                        <Link href={objectiveUrl(a.objective_id, a.task_id)}>
                          {a.objective_title}
                          {a.task_key && `, ${a.task_key}`}
                        </Link>
                      )}
                      {a.comment && <p className="muted prose">{a.comment}</p>}
                    </td>
                    <td className="right">
                      <Time value={a.decided_at} />
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </Section>
    </div>
  );
}
