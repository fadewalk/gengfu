import { useI18n } from "@/i18n/hooks/useI18n";
import { Client } from "./client";

export default function Page() {
  return <Client />;
}

export const metadata = {
  title: "更夫 - 关联规则",
  description: "Create correlation rules to group alerts into incidents",
};
