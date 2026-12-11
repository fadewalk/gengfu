import { useI18n } from "@/i18n/hooks/useI18n";
import { WorkflowBuilderWidget } from "@/widgets/workflow-builder";
import { Metadata } from "next";

type PageProps = {
  params: Promise<{ workflow: string; workflowId: string }>;
  searchParams: Promise<{ [key: string]: string | string[] | undefined }>;
};

export default async function WorkflowBuilderPage(props: PageProps) {
  const params = await props.params;
  return (
    <WorkflowBuilderWidget
      workflowRaw={params.workflow}
      workflowId={params.workflowId}
      standalone={true}
    />
  );
}

export const metadata: Metadata = {
  title: "更夫 - 工作流编排",
  description: "Build workflows with a UI builder.",
};
