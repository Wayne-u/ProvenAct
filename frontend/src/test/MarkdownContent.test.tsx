import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { MarkdownContent } from "../shared/MarkdownContent";

describe("MarkdownContent", () => {
  it("switches between rendered Markdown and plain text", () => {
    const { rerender } = render(<MarkdownContent enabled text={"# 标题\n\n- 条目"} />);
    expect(screen.getByRole("heading", { name: "标题" })).toBeInTheDocument();
    expect(screen.getByText("条目")).toBeInTheDocument();

    rerender(<MarkdownContent enabled={false} text="# 标题" />);
    expect(screen.queryByRole("heading", { name: "标题" })).not.toBeInTheDocument();
    expect(screen.getByText("# 标题")).toBeInTheDocument();
  });
});
