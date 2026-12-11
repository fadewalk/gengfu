import { useI18n } from "@/i18n/hooks/useI18n";
import { Client } from "./client";

export default function Page() {
  return <Client />;
}

export const metadata = {
  title: "更夫 - 去重规则",
  description: "Set up rules to deduplicate similar alerts",
};
