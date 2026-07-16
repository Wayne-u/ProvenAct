import { Check, FlaskConical, LoaderCircle, Plus, Upload } from 'lucide-react'
import { type FormEvent, useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { ErrorNote, PageHeader, StatusBadge } from '../../app/AppPrimitives'
import { api } from '../../shared/api'
import type { DocumentFolder, EvaluationCase, EvaluationDataset, EvaluationRun } from '../../shared/types'
import { folderPath } from '../chat/mentions'
import { useCurrentKnowledgeBase } from './currentKnowledgeBase'
import { useApp } from '../../app/AppContext'

type BudgetPolicy = 'adaptive' | 'economy'
type CaseStatus = 'draft' | 'approved'

export function EvaluationPage() {
  const knowledgeBase = useCurrentKnowledgeBase()
  const { modelProfiles } = useApp()
  const [datasets, setDatasets] = useState<EvaluationDataset[]>([])
  const [datasetId, setDatasetId] = useState('')
  const [cases, setCases] = useState<EvaluationCase[]>([])
  const [runs, setRuns] = useState<EvaluationRun[]>([])
  const [folders, setFolders] = useState<DocumentFolder[]>([])
  const [folderIds, setFolderIds] = useState<string[]>([])
  const profiles = useMemo(
    () => modelProfiles.filter((item) => item.kind === 'chat' && item.is_enabled),
    [modelProfiles],
  )
  const [answerProfileId, setAnswerProfileId] = useState('')
  const [judgeProfileId, setJudgeProfileId] = useState('')
  const [plannerProfileId, setPlannerProfileId] = useState('')
  const [budgetPolicy, setBudgetPolicy] = useState<BudgetPolicy>('adaptive')
  const [datasetName, setDatasetName] = useState('')
  const [question, setQuestion] = useState('')
  const [reference, setReference] = useState('')
  const [relevantDocs, setRelevantDocs] = useState('')
  const [expectedEvidence, setExpectedEvidence] = useState('')
  const [tags, setTags] = useState('')
  const [notes, setNotes] = useState('')
  const [answerable, setAnswerable] = useState(true)
  const [caseStatus, setCaseStatus] = useState<CaseStatus>('draft')
  const [error, setError] = useState('')
  const [folderError, setFolderError] = useState('')
  const [pollError, setPollError] = useState('')
  const [busyAction, setBusyAction] = useState('')
  const importInput = useRef<HTMLInputElement>(null)
  const selectedDatasetId = useRef('')
  const requestGeneration = useRef(0)
  const actionLock = useRef('')

  useEffect(() => {
    const preferred = profiles.find((item) => item.is_default)?.id || profiles[0]?.id || ''
    const chooseAvailable = (current: string) => profiles.some((item) => item.id === current) ? current : preferred
    setAnswerProfileId(chooseAvailable)
    setJudgeProfileId(chooseAvailable)
    setPlannerProfileId(chooseAvailable)
  }, [profiles])

  useEffect(() => {
    setFolderError('')
    void api<DocumentFolder[]>(`/knowledge-bases/${knowledgeBase.id}/folders`)
      .then((items) => { setFolders(items); setFolderError('') })
      .catch((value: Error) => setFolderError(value.message))
  }, [knowledgeBase.id])

  const refresh = useCallback(async (requestedDatasetId = selectedDatasetId.current) => {
    const generation = ++requestGeneration.current
    try {
      const data = await api<EvaluationDataset[]>(`/evaluations/datasets?knowledge_base_id=${knowledgeBase.id}`)
      if (generation !== requestGeneration.current) return
      const activeDatasetId = data.some((item) => item.id === requestedDatasetId)
        ? requestedDatasetId
        : data[0]?.id || ''
      if (selectedDatasetId.current !== activeDatasetId) {
        setRuns([])
        setCases([])
      }
      selectedDatasetId.current = activeDatasetId
      setDatasets(data)
      setDatasetId(activeDatasetId)
      if (!activeDatasetId) {
        setRuns([])
        setCases([])
        return
      }
      const [runData, caseData] = await Promise.all([
        api<EvaluationRun[]>(`/evaluations/runs?dataset_id=${activeDatasetId}`),
        api<EvaluationCase[]>(`/evaluations/datasets/${activeDatasetId}/cases`),
      ])
      if (generation !== requestGeneration.current) return
      setRuns(runData)
      setCases(caseData)
    } catch (value) {
      if (generation === requestGeneration.current) throw value
    }
  }, [knowledgeBase.id])

  useEffect(() => {
    let active = true
    let timer: number | undefined
    const update = async () => {
      try {
        await refresh()
        setPollError('')
      } catch (value) {
        setPollError((value as Error).message)
      }
      if (active) timer = window.setTimeout(() => void update(), 3_000)
    }
    void update()
    return () => {
      active = false
      requestGeneration.current += 1
      if (timer !== undefined) window.clearTimeout(timer)
    }
  }, [refresh])

  const updateDatasetSelection = (nextDatasetId: string) => {
    requestGeneration.current += 1
    selectedDatasetId.current = nextDatasetId
    setDatasetId(nextDatasetId)
    setRuns([])
    setCases([])
  }

  const selectDataset = (nextDatasetId: string) => {
    updateDatasetSelection(nextDatasetId)
    setError('')
    void refresh(nextDatasetId)
      .then(() => setPollError(''))
      .catch((value: Error) => setPollError(value.message))
  }

  const perform = async (key: string, action: () => Promise<void>) => {
    if (actionLock.current) return
    actionLock.current = key
    setBusyAction(key)
    setError('')
    try {
      await action()
    } catch (value) {
      setError((value as Error).message)
    } finally {
      actionLock.current = ''
      setBusyAction('')
    }
  }

  const createDataset = async (event: FormEvent) => {
    event.preventDefault()
    await perform('create-dataset', async () => {
      const created = await api<EvaluationDataset>('/evaluations/datasets', {
        method: 'POST',
        body: JSON.stringify({ knowledge_base_id: knowledgeBase.id, name: datasetName }),
      })
      setDatasetName('')
      updateDatasetSelection(created.id)
      await refresh(created.id)
    })
  }

  const addCase = async (event: FormEvent) => {
    event.preventDefault()
    await perform('add-case', async () => {
      await api(`/evaluations/datasets/${datasetId}/cases`, {
        method: 'POST',
        body: JSON.stringify({
          question,
          reference_answer: reference,
          answerable,
          expected_document_ids: relevantDocs.split(',').map((item) => item.trim()).filter(Boolean),
          expected_evidence_texts: expectedEvidence.split('\n').map((item) => item.trim()).filter(Boolean),
          retrieval_folder_ids: folderIds,
          tags: tags.split(',').map((item) => item.trim()).filter(Boolean),
          notes,
          status: caseStatus,
        }),
      })
      setQuestion('')
      setReference('')
      setRelevantDocs('')
      setExpectedEvidence('')
      setTags('')
      setNotes('')
      setFolderIds([])
      setCaseStatus('draft')
      await refresh()
    })
  }

  const approveCase = (item: EvaluationCase) => perform(`approve:${item.id}`, async () => {
    await api(`/evaluations/cases/${item.id}`, { method: 'PATCH', body: JSON.stringify({ status: 'approved' }) })
    await refresh()
  })

  const importCases = async (file: File) => {
    try {
      await perform('import-cases', async () => {
        const body = new FormData()
        body.append('file', file)
        await api(`/evaluations/datasets/${datasetId}/cases/import`, { method: 'POST', body })
        await refresh()
      })
    } finally {
      if (importInput.current) importInput.current.value = ''
    }
  }

  const startRun = async () => {
    await perform('start-run', async () => {
      await api(`/evaluations/datasets/${datasetId}/runs`, {
        method: 'POST',
        body: JSON.stringify({
          answer_profile_id: answerProfileId,
          judge_profile_id: judgeProfileId,
          planner_profile_id: plannerProfileId,
          context_budget_policy: budgetPolicy,
        }),
      })
      await refresh()
    })
  }

  const canRun = knowledgeBase.retrieval_available
    && Boolean(datasetId && answerProfileId && judgeProfileId && plannerProfileId)
    && cases.some((item) => item.status === 'approved')

  return (
    <div className="page knowledge-tool-page">
      <PageHeader
        eyebrow="EVALUATION"
        title="评测实验"
        description={`端到端评测“${knowledgeBase.name}”的检索、回答、引用、拒答和 token 成本。`}
        actions={<button className="primary" disabled={!canRun || Boolean(busyAction)} onClick={() => void startRun()}>{busyAction === 'start-run' ? <LoaderCircle className="spin" size={17} /> : <FlaskConical size={17} />}{busyAction === 'start-run' ? '正在启动…' : '运行评测'}</button>}
      />
      {folderError && <ErrorNote>文件夹范围加载失败：{folderError}</ErrorNote>}
      {pollError && <ErrorNote>评测数据刷新失败：{pollError}</ErrorNote>}
      {error && <ErrorNote>{error}</ErrorNote>}
      <div className="evaluation-grid">
        <section className="eval-builder">
          <h3>评测集</h3>
          <form className="inline-form" onSubmit={createDataset}>
            <input value={datasetName} onChange={(event) => setDatasetName(event.target.value)} placeholder="新评测集名称" required />
            <button disabled={Boolean(busyAction)}>{busyAction === 'create-dataset' ? <LoaderCircle className="spin" size={16} /> : <Plus size={16} />}{busyAction === 'create-dataset' ? '正在创建…' : '创建'}</button>
          </form>
          <label>当前评测集
            <select value={datasetId} onChange={(event) => selectDataset(event.target.value)}>
              <option value="">请选择</option>
              {datasets.map((dataset) => <option key={dataset.id} value={dataset.id}>{dataset.name}</option>)}
            </select>
          </label>
          <div className="eval-transfer">
            <button type="button" disabled={!datasetId || Boolean(busyAction)} onClick={() => importInput.current?.click()}><Upload size={14} />{busyAction === 'import-cases' ? '正在导入…' : '导入 JSON/CSV'}</button>
            <input ref={importInput} hidden type="file" accept=".json,.csv" onChange={(event) => { const file = event.target.files?.[0]; if (file) void importCases(file) }} />
            {datasetId && <><a href={`/api/evaluations/datasets/${datasetId}/cases/export?format=json`}>导出 JSON</a><a href={`/api/evaluations/datasets/${datasetId}/cases/export?format=csv`}>导出 CSV</a></>}
          </div>
          <label>被测模型<select value={answerProfileId} onChange={(event) => setAnswerProfileId(event.target.value)}>{profiles.map((item) => <option key={item.id} value={item.id}>{item.name} · {item.model}</option>)}</select></label>
          <label>裁判模型<select value={judgeProfileId} onChange={(event) => setJudgeProfileId(event.target.value)}>{profiles.map((item) => <option key={item.id} value={item.id}>{item.name} · {item.model}</option>)}</select></label>
          <label>规划模型<select value={plannerProfileId} onChange={(event) => setPlannerProfileId(event.target.value)}>{profiles.map((item) => <option key={item.id} value={item.id}>{item.name} · {item.model}</option>)}</select></label>
          <label>上下文预算<select value={budgetPolicy} onChange={(event) => setBudgetPolicy(event.target.value as BudgetPolicy)}><option value="adaptive">自适应 8K/16K/32K</option><option value="economy">经济模式 4K/8K/16K</option></select></label>
          <hr />
          <h3>添加评测问题</h3>
          <form className="form-stack" onSubmit={addCase}>
            <label>问题<textarea value={question} onChange={(event) => setQuestion(event.target.value)} required /></label>
            <label>参考答案<textarea value={reference} onChange={(event) => setReference(event.target.value)} /></label>
            <label>预期文档 ID<input value={relevantDocs} onChange={(event) => setRelevantDocs(event.target.value)} placeholder="多个 ID 用逗号分隔" /></label>
            <label>预期证据（每行一条）<textarea value={expectedEvidence} onChange={(event) => setExpectedEvidence(event.target.value)} /></label>
            <label>标签<input value={tags} onChange={(event) => setTags(event.target.value)} placeholder="fact, manual, code" /></label>
            <label>备注<textarea value={notes} onChange={(event) => setNotes(event.target.value)} /></label>
            <fieldset className="retrieval-scope">
              <legend>用例检索范围 · {folderIds.length ? `${folderIds.length} 个文件夹` : '全部资料'}</legend>
              {folders.map((folder) => <label key={folder.id}><input type="checkbox" checked={folderIds.includes(folder.id)} onChange={() => setFolderIds((items) => items.includes(folder.id) ? items.filter((id) => id !== folder.id) : [...items, folder.id])} />@{folderPath(folder, folders)}</label>)}
            </fieldset>
            <label className="checkbox-line"><input type="checkbox" checked={answerable} onChange={(event) => setAnswerable(event.target.checked)} />资料中可回答</label>
            <label>状态<select value={caseStatus} onChange={(event) => setCaseStatus(event.target.value as CaseStatus)}><option value="draft">草稿（推荐先审核）</option><option value="approved">已审核</option></select></label>
            <button disabled={!datasetId || Boolean(busyAction)}>{busyAction === 'add-case' ? '正在添加…' : '添加用例'}</button>
          </form>
        </section>
        <section className="eval-results">
          <div className="panel-heading"><div><span className="eyebrow">CASES</span><h2>用例与运行</h2></div><span>{cases.filter((item) => item.status === 'approved').length}/{cases.length} 已审核</span></div>
          <div className="eval-case-list">
            {cases.map((item) => <article className="run-card" key={item.id}><div className="run-card-head"><strong>{item.question}</strong><StatusBadge status={item.status} /></div><small>{item.answerable ? '可回答' : '应拒答'} · {item.retrieval_folder_ids.length ? `${item.retrieval_folder_ids.length} 个文件夹` : '全部资料'}</small>{item.status === 'draft' && <button disabled={Boolean(busyAction)} onClick={() => void approveCase(item)}><Check size={14} />{busyAction === `approve:${item.id}` ? '正在审核…' : '审核通过'}</button>}</article>)}
          </div>
          <div className="panel-heading"><div><span className="eyebrow">RUNS</span><h2>评测结果</h2></div></div>
          {runs.map((run) => {
            const metrics = JSON.parse(run.metrics_json) as Record<string, unknown>
            return <article className="run-card" key={run.id}><div className="run-card-head"><div><StatusBadge status={run.status} /><time>{new Date(run.created_at).toLocaleString()}</time></div><code>{run.id.slice(0, 8)}</code></div>{run.status === 'succeeded' && <div className="metric-grid">{Object.entries(metrics).map(([name, value]) => <div key={name}><small>{name.replace('_', '@')}</small><strong>{typeof value === 'number' ? value.toFixed(3) : String(value)}</strong></div>)}</div>}{run.error && <ErrorNote>{run.error}</ErrorNote>}</article>
          })}
          {!runs.length && <div className="blank-canvas compact"><FlaskConical size={30} /><h3>暂无评测运行</h3><p>审核用例后开始第一次评测。</p></div>}
        </section>
      </div>
    </div>
  )
}
