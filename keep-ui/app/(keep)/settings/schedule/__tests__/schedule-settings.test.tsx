import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import ScheduleSettings from "../schedule-settings";
import { useApi } from "@/shared/lib/hooks/useApi";

jest.mock("@/shared/ui", () => ({
  showErrorToast: jest.fn(),
}));

const mockGet = jest.fn();
const mockPost = jest.fn();
const mockPut = jest.fn();
const mockDelete = jest.fn();

const scheduleFixture = {
  id: 1,
  name: "支付值班",
  timezone: "Asia/Shanghai",
  rotation_type: "daily",
  rotation_starts_at: "2030-01-01T00:00:00",
  current_oncall: "Alice",
  active_override: {
    id: 9,
    schedule_id: 1,
    start_at: "2030-01-01T00:00:00",
    end_at: "2030-01-02T00:00:00",
    substitute_name: "李四",
    substitute_phone: null,
    substitute_email: null,
    override_type: "holiday",
    reason: "国庆替班",
    created_by: null,
  },
  escalation_policy: null,
  members: [{ id: 1, name: "Alice", phone: "", email: "", position: 0 }],
};

const overrideFixture = {
  id: 9,
  schedule_id: 1,
  start_at: "2030-01-01T00:00:00",
  end_at: "2030-01-02T00:00:00",
  substitute_name: "李四",
  substitute_phone: "13800000000",
  substitute_email: null,
  override_type: "holiday",
  reason: "国庆替班",
  created_by: null,
};

const policyFixture = {
  schedule_id: 1,
  name: "升级策略",
  enabled: true,
  repeat_limit: 2,
  levels: [
    {
      level: 1,
      delay_minutes: 5,
      target_type: "member",
      target_name: "Bob",
      target_phone: "13900000000",
      target_email: "",
    },
  ],
  exists: true,
};

describe("ScheduleSettings", () => {
  beforeEach(() => {
    jest.clearAllMocks();
    (useApi as unknown as jest.Mock).mockReturnValue({
      get: mockGet,
      post: mockPost,
      put: mockPut,
      delete: mockDelete,
      isReady: () => true,
    });
    mockGet.mockImplementation((url: string) => {
      if (url === "/schedules") return Promise.resolve({ schedules: [scheduleFixture] });
      if (url.startsWith("/ack/stats")) {
        return Promise.resolve({ total: 10, claimed: 8, mtta_seconds: 300 });
      }
      if (url.startsWith("/ack/recent")) return Promise.resolve({ records: [] });
      if (url.startsWith("/schedules/1/preview")) {
        return Promise.resolve({
          schedule: "支付值班",
          rotation_type: "daily",
          days: 31,
          rotation: [
            {
              date: "2030-01-01",
              member: "李四",
              is_override: true,
              override_reason: "国庆替班",
            },
          ],
        });
      }
      if (url.startsWith("/schedules/1/overrides")) {
        return Promise.resolve({ overrides: [overrideFixture] });
      }
      if (url.startsWith("/schedules/1/escalation-policy")) {
        return Promise.resolve(policyFixture);
      }
      return Promise.resolve({});
    });
    mockPost.mockResolvedValue({ id: 10 });
    mockPut.mockResolvedValue(policyFixture);
    mockDelete.mockResolvedValue({ deleted: 9 });
  });

  it("calls /ack/stats and /ack/recent (never the legacy /acks/* path) and renders the active override badge", async () => {
    render(<ScheduleSettings />);

    await screen.findByTestId("schedule-card-1");

    const calledUrls = mockGet.mock.calls.map((c) => c[0] as string);
    expect(calledUrls.some((u) => u.startsWith("/ack/stats?"))).toBe(true);
    expect(calledUrls.some((u) => u.startsWith("/ack/recent?"))).toBe(true);
    // 历史错路径回归：不允许出现 /acks/*
    expect(calledUrls.some((u) => u.startsWith("/acks/"))).toBe(false);

    // 当前生效调班橙色提示徽标（t 被 mock 为返回 key，插值不展开）
    const badge = await screen.findByTestId("active-override-1");
    expect(badge).toHaveTextContent("schedule.activeOverride");

    // preview 的 is_override 高亮（橙色边框）
    const previewCell = await screen.findByTestId("preview-1-2030-01-01");
    expect(previewCell.className).toContain("border-orange-400");
  });

  it("opens the overrides panel, lists existing overrides and creates a new one via POST /schedules/{id}/overrides", async () => {
    render(<ScheduleSettings />);
    await screen.findByTestId("schedule-card-1");

    fireEvent.click(screen.getByTestId("toggle-overrides-1"));
    const panel = await screen.findByTestId("overrides-panel-1");

    await waitFor(() =>
      expect(mockGet).toHaveBeenCalledWith("/schedules/1/overrides")
    );
    expect(await screen.findByTestId("override-item-9")).toHaveTextContent("李四");

    // 填写添加表单并提交
    fireEvent.change(
      screen.getByPlaceholderText("schedule.overrideSubstituteName"),
      { target: { value: "王五" } }
    );
    fireEvent.change(screen.getByPlaceholderText("schedule.overrideSubstitutePhone"), {
      target: { value: "13700000000" },
    });
    fireEvent.click(
      within(panel).getByRole("button", { name: "schedule.overrideAdd" })
    );

    await waitFor(() =>
      expect(mockPost).toHaveBeenCalledWith(
        "/schedules/1/overrides",
        expect.objectContaining({
          substitute_name: "王五",
          substitute_phone: "13700000000",
          override_type: "swap",
        })
      )
    );
  });

  it("deletes an override via DELETE /schedules/{id}/overrides/{overrideId}", async () => {
    render(<ScheduleSettings />);
    await screen.findByTestId("schedule-card-1");

    fireEvent.click(screen.getByTestId("toggle-overrides-1"));
    const item = await screen.findByTestId("override-item-9");
    fireEvent.click(
      within(item).getByRole("button", { name: "common.delete" })
    );

    await waitFor(() =>
      expect(mockDelete).toHaveBeenCalledWith("/schedules/1/overrides/9")
    );
  });

  it("opens the escalation policy panel, edits a level and saves via PUT /schedules/{id}/escalation-policy", async () => {
    render(<ScheduleSettings />);
    await screen.findByTestId("schedule-card-1");

    fireEvent.click(screen.getByTestId("toggle-policy-1"));
    const panel = await screen.findByTestId("policy-panel-1");

    await waitFor(() =>
      expect(mockGet).toHaveBeenCalledWith("/schedules/1/escalation-policy")
    );
    const levelRow = await screen.findByTestId("escalation-level-1-0");
    // 输入框 value 不体现在 textContent，按 value 断言；等待策略数据异步就位
    await waitFor(() =>
      expect(within(levelRow).getByDisplayValue("Bob")).toBeInTheDocument()
    );
    const targetTypeSelect = within(levelRow).getByLabelText(
      "schedule.escalationTargetType"
    ) as HTMLSelectElement;
    expect(targetTypeSelect.value).toBe("member");

    // 调整延时分钟
    const delayInput = within(levelRow).getByLabelText("schedule.escalationDelay");
    fireEvent.change(delayInput, { target: { value: "15" } });

    fireEvent.click(
      within(panel).getByRole("button", { name: "schedule.escalationSave" })
    );

    await waitFor(() =>
      expect(mockPut).toHaveBeenCalledWith(
        "/schedules/1/escalation-policy",
        expect.objectContaining({
          enabled: true,
          repeat_limit: 2,
          levels: [
            expect.objectContaining({
              level: 1,
              delay_minutes: 15,
              target_type: "member",
              target_name: "Bob",
            }),
          ],
        })
      )
    );
  });
});
