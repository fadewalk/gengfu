import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import OperationsClient from "../operations-client";
import { useApi } from "@/shared/lib/hooks/useApi";

jest.mock("@/shared/ui", () => ({
  showErrorToast: jest.fn(),
  showSuccessToast: jest.fn(),
}));

const mockGet = jest.fn();

const summaryFixture = {
  tenant_id: "keep",
  days: 7,
  since: "2026-12-11T00:00:00",
  generated_at: "2026-12-18T00:00:00",
  noise_reduction: {
    raw_alerts: 1000,
    unique_alerts: 200,
    incidents_count: 50,
    dedup_saved: 800,
    noise_reduction_rate: 95,
    dedup_compression_rate: 80,
    overall_reduction_rate: 95,
    overall_reduction_rate_note: "综合事件收敛降噪率",
  },
  alerts: { total: 1000, unique_fingerprints: 200 },
  incidents: { total: 50, resolved: 40, unresolved: 10, avg_mttr_seconds: 3600 },
  oncall: {
    total_notifications: 100,
    acked: 90,
    timed_out_unacked: 5,
    ack_rate: 90,
    avg_mtta_seconds: 300,
    ack_timeout_minutes: 30,
    by_schedule: [
      {
        schedule_name: "SRE 一值",
        total_notifications: 60,
        acked: 58,
        timed_out_unacked: 2,
        ack_rate: 96.7,
        avg_mtta_seconds: 240,
      },
      {
        schedule_name: "支付值班",
        total_notifications: 40,
        acked: 32,
        timed_out_unacked: 3,
        ack_rate: 80,
        avg_mtta_seconds: 480,
      },
    ],
  },
  daily_trend: [
    {
      date: "2026-12-17",
      alerts_count: 120,
      incidents_count: 6,
      acked_count: 10,
      mtta_seconds: 300,
    },
  ],
  top_noisy_alerts: [{ name: "HighCPU", count: 300, percentage: 30 }],
  provider_distribution: [{ provider_type: "prometheus", count: 700, percentage: 70 }],
};

describe("OperationsClient", () => {
  beforeEach(() => {
    jest.clearAllMocks();
    (useApi as unknown as jest.Mock).mockReturnValue({
      get: mockGet,
      post: jest.fn(),
      put: jest.fn(),
      delete: jest.fn(),
      isReady: () => true,
    });
    mockGet.mockImplementation((url: string) => {
      if (url.includes("days=30")) return Promise.resolve({ ...summaryFixture, days: 30 });
      if (url.includes("days=90")) return Promise.resolve({ ...summaryFixture, days: 90 });
      return Promise.resolve(summaryFixture);
    });
  });

  it("fetches /analytics/summary?days=7 on mount and renders the noise reduction KPIs", async () => {
    render(<OperationsClient />);

    await screen.findByTestId("kpi-cards");
    expect(mockGet).toHaveBeenCalledWith("/analytics/summary?days=7");

    // 原始告警 / 去重指纹 / 收敛事件
    expect(screen.getByTestId("kpi-raw-alerts")).toHaveTextContent("1000");
    expect(screen.getByTestId("kpi-fingerprints")).toHaveTextContent("200");
    expect(screen.getByTestId("kpi-incidents")).toHaveTextContent("50");

    // 降噪漏斗：去重节省 80%，综合降噪 95%
    const funnel = await screen.findByTestId("noise-funnel");
    expect(funnel).toHaveTextContent("-80%");
    expect(funnel).toHaveTextContent("-95%");
  });

  it("renders MTTR / MTTA and the unacknowledged backlog", async () => {
    render(<OperationsClient />);
    await screen.findByTestId("kpi-cards");

    // 3600s -> 1h；300s -> 5 分钟（t 被 mock 为返回 key）
    expect(screen.getByTestId("kpi-mttr")).toHaveTextContent("1h");
    expect(screen.getByTestId("kpi-mtta")).toHaveTextContent("5 schedule.minutes");
    expect(screen.getByTestId("kpi-backlog")).toHaveTextContent("5");
  });

  it("renders the on-call schedule ranking, top noisy alerts and daily trend", async () => {
    render(<OperationsClient />);

    const ranking = await screen.findByTestId("schedule-ranking");
    expect(ranking).toHaveTextContent("SRE 一值");
    expect(ranking).toHaveTextContent("96.7%");
    expect(ranking).toHaveTextContent("支付值班");

    const noisy = await screen.findByTestId("top-noisy");
    expect(noisy).toHaveTextContent("HighCPU");
    expect(noisy).toHaveTextContent("30%");

    const providers = await screen.findByTestId("provider-distribution");
    expect(providers).toHaveTextContent("prometheus");
    expect(providers).toHaveTextContent("70%");

    const trend = await screen.findByTestId("daily-trend");
    expect(trend).toHaveTextContent("2026-12-17");
    expect(trend).toHaveTextContent("120");
    expect(trend).toHaveTextContent("10");
  });

  it("switches the time window and refetches with the new days parameter", async () => {
    render(<OperationsClient />);
    await screen.findByTestId("kpi-cards");

    fireEvent.click(screen.getByTestId("days-btn-30"));
    await waitFor(() =>
      expect(mockGet).toHaveBeenCalledWith("/analytics/summary?days=30")
    );

    fireEvent.click(screen.getByTestId("days-btn-90"));
    await waitFor(() =>
      expect(mockGet).toHaveBeenCalledWith("/analytics/summary?days=90")
    );
  });
});
