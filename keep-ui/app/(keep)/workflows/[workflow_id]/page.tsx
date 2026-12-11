import { useI18n } from "@/i18n/hooks/useI18n";
import { Metadata } from "next";
import WorkflowDetailPage from "./workflow-detail-page";
import { getWorkflowWithRedirectSafe } from "@/shared/api/workflows";

export default async function Page(props: {
  params: Promise<{ workflow_id: string }>;
}) {
  const params = await props.params;
  const initialData = await getWorkflowWithRedirectSafe(params.workflow_id);
  return <WorkflowDetailPage params={params} initialData={initialData} />;
}

export const metadata: Metadata = {
  title: "更夫 - 工作流执行记录",
  description: "View and manage workflow executions.",
};
