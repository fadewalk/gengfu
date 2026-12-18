import { Suspense } from "react";
import OperationsClient from "./operations-client";

export default function Page() {
  return (
    <Suspense>
      <OperationsClient />
    </Suspense>
  );
}

export const metadata = {
  title: "更夫 - 效能运营大盘",
  description: "告警降噪、MTTR/MTTA 与值班响应效能分析。",
};
