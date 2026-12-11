import { useI18n } from "@/i18n/hooks/useI18n";
import { AIPlugins } from "./ai-plugins";

export default function Page() {
  return <AIPlugins />;
}

export const metadata = {
  title: "更夫 - AI 关联",
  description:
    "Correlate Alerts and Incidents with AI to identify patterns and trends.",
};
