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

  it("renders GFM tables through the shared Markdown component", () => {
    render(<MarkdownContent enabled text={"| 项目 | 说明 |\n| --- | --- |\n| RBS | 很长的说明文本 |"} />);

    expect(screen.getByRole("table")).toBeInTheDocument();
    expect(screen.getByRole("cell", { name: "很长的说明文本" })).toBeInTheDocument();
  });
});
