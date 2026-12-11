import "@testing-library/jest-dom/vitest";
import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { SafeExternalLink, SeverityBadge, StatusBadge } from "../components/ui/Badges";
import { formatDurationSeconds, toSafeHttpUrl } from "../utils/format";

describe("UI Badges & Security Formatting", () => {
  it("renders severity and status badges", () => {
    render(
      <div>
        <SeverityBadge severity="P1" />
        <StatusBadge status="triggered" />
      </div>,
    );
    expect(screen.getByText("P1")).toBeInTheDocument();
    expect(screen.getByText("triggered")).toBeInTheDocument();
  });

  it("blocks dangerous non-http runbook URLs", () => {
    expect(toSafeHttpUrl("javascript:alert(1)")).toBeNull();
    expect(toSafeHttpUrl("data:text/html,<script>1</script>")).toBeNull();
    expect(toSafeHttpUrl("https://runbooks.internal/db")).toBe("https://runbooks.internal/db");

    const { container } = render(
      <div>
        <SafeExternalLink href="javascript:alert(1)" label="Unsafe" />
        <SafeExternalLink href="https://runbooks.internal/db" label="Safe Runbook" />
      </div>,
    );
    expect(screen.queryByText("Unsafe")).not.toBeInTheDocument();
    expect(screen.getByText("Safe Runbook")).toHaveAttribute("href", "https://runbooks.internal/db");
    expect(container.querySelectorAll("a")).toHaveLength(1);
  });

  it("formats MTTA/MTTR durations accurately", () => {
    expect(formatDurationSeconds(null)).toBe("—");
    expect(formatDurationSeconds(42)).toBe("42s");
    expect(formatDurationSeconds(185)).toBe("3m 5s");
  });
});
