import { useI18n } from "@/i18n/hooks/useI18n";
import { Suspense } from "react";
import SettingsPage from "./settings.client";

export default function Page() {
  return (
    <Suspense>
      <SettingsPage />
    </Suspense>
  );
}

export const metadata = {
  title: "更夫 - 设置",
  description: "配置你的更夫。",
};
