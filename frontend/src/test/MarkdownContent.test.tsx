import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import mermaid from 'mermaid'

import { MarkdownContent, StreamingMarkdownContent } from "../shared/MarkdownContent";

vi.mock('mermaid', () => ({
  default: {
    initialize: vi.fn(),
    parse: vi.fn().mockResolvedValue(true),
    render: vi.fn().mockResolvedValue({ svg: '<svg viewBox="0 0 1600 900"><text>flowchart</text></svg>' }),
  },
}))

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

  it('keeps completed Markdown blocks stable while rendering the live tail', () => {
    const { rerender } = render(<StreamingMarkdownContent text={'# 标题\n\n正在生成'} />)
    const heading = screen.getByRole('heading', { name: '标题' })

    rerender(<StreamingMarkdownContent text={'# 标题\n\n正在生成后续内容'} />)

    expect(screen.getByRole('heading', { name: '标题' })).toBe(heading)
    expect(screen.getByText('正在生成后续内容')).toBeInTheDocument()
  })

  it("renders inline and display LaTeX with KaTeX", () => {
    const { container } = render(
      <MarkdownContent enabled text={"行内公式 $r_t = \\sigma(W_r x_t)$。\n\n$$\nh_t = (1-z_t) \\odot h_{t-1} + z_t \\odot \\tilde{h}_t\n$$"} />,
    );

    expect(container.querySelectorAll(".katex")).toHaveLength(2);
    expect(container.querySelector(".katex-display .katex")).toBeInTheDocument();
    expect(container.querySelectorAll(".katex-mathml math")).toHaveLength(2);
  });

  it('renders Mermaid fenced blocks as diagrams', async () => {
    render(<MarkdownContent enabled text={'```mermaid\ngraph TD\nA-->B\nstyle A fill:#000\n```'} />)

    const diagram = await screen.findByRole('img', { name: 'Mermaid 图形' })
    await waitFor(() => expect(diagram.querySelector('svg')).toBeInTheDocument())
    const svg = diagram.querySelector('svg')!
    expect(svg).toHaveStyle({ width: '1600px', height: '900px' })
    expect(mermaid.initialize).toHaveBeenCalledWith(expect.objectContaining({
      theme: 'base',
      suppressErrorRendering: true,
      secure: expect.arrayContaining(['theme', 'themeVariables']),
      themeVariables: expect.objectContaining({
        darkMode: false,
        mainBkg: '#ffffff',
        nodeTextColor: '#242424',
        clusterBkg: '#fafafa',
      }),
    }))
    expect(mermaid.parse).toHaveBeenCalledWith('graph TD\nA-->B')
    expect(mermaid.render).toHaveBeenCalledWith(expect.any(String), 'graph TD\nA-->B')

    Object.defineProperties(diagram, {
      scrollLeft: { value: 100, writable: true },
      scrollTop: { value: 50, writable: true },
      setPointerCapture: { value: vi.fn() },
      releasePointerCapture: { value: vi.fn() },
    })
    fireEvent.pointerDown(diagram, { button: 0, pointerId: 1, clientX: 100, clientY: 100 })
    fireEvent.pointerMove(diagram, { pointerId: 1, clientX: 70, clientY: 60 })
    expect(diagram.scrollLeft).toBe(130)
    expect(diagram.scrollTop).toBe(90)
    fireEvent.pointerUp(diagram, { pointerId: 1 })
  })

  it('shows a compact error when Mermaid syntax is invalid', async () => {
    vi.mocked(mermaid.parse).mockRejectedValueOnce(new Error('Parse error on line 3'))

    render(<MarkdownContent enabled text={'```mermaid\ngraph TD\nA--\n```'} />)

    expect(await screen.findByRole('alert')).toHaveTextContent('Mermaid 语法错误（第 3 行）')
    expect(document.body).not.toHaveTextContent('Syntax error in text')
  })
});
