import { useEffect, useId, useRef, useState, type PointerEvent } from 'react'

let mermaidPromise: Promise<(typeof import('mermaid'))['default']> | null = null

const lightTheme = {
  canvas: '#f5f5f4',
  node: '#ffffff',
  nodeText: '#242424',
  border: '#a8a8a5',
  line: '#555552',
  secondary: '#ececea',
  cluster: '#fafafa',
}

function loadMermaid() {
  if (!mermaidPromise) {
    mermaidPromise = import('mermaid').then(({ default: mermaid }) => {
      mermaid.initialize({
        startOnLoad: false,
        suppressErrorRendering: true,
        securityLevel: 'strict',
        secure: ['secure', 'securityLevel', 'startOnLoad', 'maxTextSize', 'suppressErrorRendering', 'maxEdges', 'theme', 'themeVariables'],
        theme: 'base',
        themeVariables: {
          darkMode: false,
          background: lightTheme.canvas,
          primaryColor: lightTheme.node,
          primaryTextColor: lightTheme.nodeText,
          primaryBorderColor: lightTheme.border,
          lineColor: lightTheme.line,
          secondaryColor: lightTheme.secondary,
          tertiaryColor: lightTheme.cluster,
          mainBkg: lightTheme.node,
          nodeBorder: lightTheme.border,
          nodeTextColor: lightTheme.nodeText,
          textColor: lightTheme.nodeText,
          clusterBkg: lightTheme.cluster,
          clusterBorder: lightTheme.border,
          edgeLabelBackground: lightTheme.canvas,
        },
      })
      return mermaid
    })
  }
  return mermaidPromise
}

function normalizedChart(chart: string) {
  return chart.replace(/^\s*(?:style|classDef|linkStyle)\b.*$/gim, '').trim()
}

function naturalSizeSvg(svg: string) {
  const rootEnd = svg.indexOf('>')
  const root = svg.slice(0, rootEnd)
  const viewBox = root.match(/\bviewBox=(['"])(.*?)\1/i)?.[2].trim().split(/[ ,]+/).map(Number)
  if (viewBox?.length !== 4 || !viewBox.every(Number.isFinite)) throw new Error('Mermaid SVG 缺少有效 viewBox')
  const size = `width: ${Math.ceil(viewBox[2])}px; height: ${Math.ceil(viewBox[3])}px;`
  const cleanRoot = root.replace(/\s(?:width|height)=(['"])(.*?)\1/gi, '')
  const sizedRoot = /\sstyle=(['"])(.*?)\1/i.test(cleanRoot)
    ? cleanRoot.replace(/\sstyle=(['"])(.*?)\1/i, (_, quote, style) => ` style=${quote}${style}; ${size}${quote}`)
    : cleanRoot.replace('<svg', `<svg style="${size}"`)
  return sizedRoot + svg.slice(rootEnd)
}

function renderErrorMessage(reason: unknown) {
  const detail = reason instanceof Error ? reason.message : String(reason)
  const line = detail.match(/line\s+(\d+)/i)?.[1]
  return line ? `Mermaid 语法错误（第 ${line} 行）` : 'Mermaid 图形无法渲染'
}

export function MermaidDiagram({ chart }: { chart: string }) {
  const reactId = useId()
  const [svg, setSvg] = useState('')
  const [error, setError] = useState('')
  const [dragging, setDragging] = useState(false)
  const viewport = useRef<HTMLDivElement>(null)
  const drag = useRef<{ x: number; y: number; left: number; top: number } | null>(null)

  useEffect(() => {
    let current = true
    const id = `mermaid-${reactId.replace(/[^a-zA-Z0-9_-]/g, '')}`
    setSvg('')
    setError('')
    void loadMermaid()
      .then(async (mermaid) => {
        const source = normalizedChart(chart)
        await mermaid.parse(source)
        return mermaid.render(id, source)
      })
      .then((result) => { if (current) setSvg(naturalSizeSvg(result.svg)) })
      .catch((reason) => { if (current) setError(renderErrorMessage(reason)) })
    return () => { current = false }
  }, [chart, reactId])

  const startDrag = (event: PointerEvent<HTMLDivElement>) => {
    if (event.button !== 0 || !viewport.current) return
    drag.current = {
      x: event.clientX,
      y: event.clientY,
      left: viewport.current.scrollLeft,
      top: viewport.current.scrollTop,
    }
    event.currentTarget.setPointerCapture(event.pointerId)
    setDragging(true)
    event.preventDefault()
  }

  const moveDrag = (event: PointerEvent<HTMLDivElement>) => {
    if (!drag.current || !viewport.current) return
    viewport.current.scrollLeft = drag.current.left - (event.clientX - drag.current.x)
    viewport.current.scrollTop = drag.current.top - (event.clientY - drag.current.y)
  }

  const stopDrag = (event: PointerEvent<HTMLDivElement>) => {
    if (!drag.current) return
    drag.current = null
    event.currentTarget.releasePointerCapture(event.pointerId)
    setDragging(false)
  }

  if (error) return <div className="mermaid-error" role="alert">{error}</div>
  return <div
    ref={viewport}
    className={`mermaid-diagram${dragging ? ' dragging' : ''}`}
    role="img"
    aria-label="Mermaid 图形"
    tabIndex={0}
    onPointerDown={startDrag}
    onPointerMove={moveDrag}
    onPointerUp={stopDrag}
    onPointerCancel={stopDrag}
    dangerouslySetInnerHTML={{ __html: svg }}
  />
}
