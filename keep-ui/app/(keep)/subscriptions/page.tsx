import { Suspense } from "react";
import SubscriptionsClient from "./subscriptions-client";

export default function Page() {
  return (
    <Suspense>
      <SubscriptionsClient />
    </Suspense>
  );
}

export const metadata = {
  title: "更夫 - 告警订阅",
  description: "个人告警订阅：按 CEL 过滤并推送至钉钉/企微/飞书/Webhook。",
};
