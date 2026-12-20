import { describe, expect, it } from "vitest";

import { CATEGORY_LABELS, formatDate, formatMoney, label, relativeTime } from "./format";

describe("format helpers", () => {
  it("formats money from the API's decimal strings", () => {
    expect(formatMoney("4850.00")).toBe("$4,850.00");
    expect(formatMoney("612.4")).toBe("$612.40");
  });

  it("keeps calendar dates on the same day in any timezone", () => {
    expect(formatDate("2026-12-21")).toBe("Dec 21, 2026");
    expect(formatDate(null)).toBe("—");
  });

  it("describes how long ago something happened", () => {
    const now = new Date("2026-12-19T12:00:00Z");
    expect(relativeTime("2026-12-19T11:59:50Z", now)).toBe("just now");
    expect(relativeTime("2026-12-19T11:15:00Z", now)).toBe("45m ago");
    expect(relativeTime("2026-12-19T07:00:00Z", now)).toBe("5h ago");
    expect(relativeTime("2026-12-17T12:00:00Z", now)).toBe("2d ago");
  });

  it("falls back to a readable label for unknown keys", () => {
    expect(label(CATEGORY_LABELS, "bank_details_change")).toBe("Bank details change");
    expect(label(CATEGORY_LABELS, "new_category")).toBe("new category");
  });
});
