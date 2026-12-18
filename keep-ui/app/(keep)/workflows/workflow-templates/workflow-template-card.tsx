import { useI18n } from "@/i18n/hooks/useI18n";
import { WorkflowSteps } from "../workflows-steps";
import { WorkflowTemplate } from "@/shared/api/workflows";
import { Button, Card } from "@tremor/react";
import { useRouter } from "next/navigation";
import Skeleton from "react-loading-skeleton";
import "react-loading-skeleton/dist/skeleton.css";

export const WorkflowTemplateCard: React.FC<{ template: WorkflowTemplate }> = ({
  template,
}) => {
  const router = useRouter();
  const { t } = useI18n();
  const isRecommended =
    !!template?.is_recommended ||
    !!template?.workflow_raw_id?.startsWith("gengfu-");
  const handlePreview = (template: WorkflowTemplate) => {
    localStorage.setItem("preview_workflow", JSON.stringify(template));
    router.push(`/workflows/preview/${template.workflow_raw_id}`);
  };
  const getNameFromId = (id: string) => {
    if (!id) {
      return "";
    }
    return id.split("-").join(" ");
  };
  return (
    <Card
      className={`p-4 flex flex-col justify-between w-full border-2 hover:border-orange-400 gap-2 ${
        isRecommended
          ? "border-orange-200 bg-orange-50/40 dark:bg-orange-500/5"
          : "border-transparent"
      }`}
      onClick={(e) => {
        e.preventDefault();
        e.stopPropagation();
        handlePreview(template);
      }}
    >
      {isRecommended && (
        <div>
          <span
            data-testid="gengfu-recommended-badge"
            className="inline-flex items-center gap-1 rounded-full border border-orange-200 bg-orange-50 px-2 py-0.5 text-xs font-medium text-orange-700"
          >
            {t("workflows.templates.recommended")}
          </span>
        </div>
      )}
      <div className="min-h-36">
        {template && <WorkflowSteps workflow={template.workflow} />}
        {!template && <Skeleton className="h-4 w-16 mb-2" />}
        <h3 className="text-lg sm:text-xl font-semibold line-clamp-2">
          {template && getNameFromId(template.workflow.id)}
          {!template && <Skeleton className="h-4 w-28 mb-2" />}
        </h3>
        <p className="mt-2 text-sm sm:text-base line-clamp-3">
          {template && template.workflow.description}
          {!template && <Skeleton className="h-16 w-full mb-2" />}
        </p>
      </div>
      <div>{template && <Button variant="secondary">{t("workflows.templates.preview")}</Button>}</div>
    </Card>
  );
};
