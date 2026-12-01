import { useMemo } from 'react'
import { BookOpen, Cpu, Lightbulb } from 'lucide-react'
import {
  effectiveKbIds,
  effectiveModel,
  effectiveSkillSlugs,
  useWorkbenchStore,
} from '@/store/workbench'
import { useComposerModels } from '@/agentos/useAgentos'
import { BudgetPicker } from './budget-picker'
import { ResourcePicker, type ResourceOption } from './resource-picker'

// Resource toolbar above the composer: model (single) + skills + knowledge
// bases (multi). Reads/writes the effective config via the workbench store,
// which transparently stages onto a pending session or PUTs to a live one.
export function ComposerToolbar() {
  const composerModels = useComposerModels()
  const availableSkills = useWorkbenchStore((s) => s.availableSkills)
  const availableKbs = useWorkbenchStore((s) => s.availableKbs)
  const applyModel = useWorkbenchStore((s) => s.applyModel)
  const applySkillSlugs = useWorkbenchStore((s) => s.applySkillSlugs)
  const applyKbIds = useWorkbenchStore((s) => s.applyKbIds)

  const model = useWorkbenchStore(effectiveModel)
  const skillSlugs = useWorkbenchStore(effectiveSkillSlugs)
  const kbIds = useWorkbenchStore(effectiveKbIds)

  const modelOptions = useMemo<ResourceOption[]>(
    () => composerModels.map((m) => ({ value: m.id, label: m.name, description: m.desc })),
    [composerModels],
  )
  const skillOptions = useMemo<ResourceOption[]>(
    () => availableSkills.map((s) => ({ value: s.slug, label: s.name, description: s.description })),
    [availableSkills],
  )
  const kbOptions = useMemo<ResourceOption[]>(
    () => availableKbs.map((k) => ({ value: k.id, label: k.name, description: k.description })),
    [availableKbs],
  )

  return (
    <div className="mx-auto mb-2 flex max-w-[780px] flex-wrap items-center gap-2">
      <ResourcePicker
        icon={Cpu}
        label="模型"
        mode="single"
        options={modelOptions}
        selected={model ? [model] : []}
        onChange={(v) => v[0] && void applyModel(v[0])}
        searchPlaceholder="搜索模型"
        emptyText="暂无可用模型"
      />
      <ResourcePicker
        icon={Lightbulb}
        label="技能"
        mode="multi"
        options={skillOptions}
        selected={skillSlugs}
        onChange={(v) => void applySkillSlugs(v)}
        searchPlaceholder="搜索技能"
        emptyText="暂无可用技能"
      />
      <ResourcePicker
        icon={BookOpen}
        label="知识库"
        mode="multi"
        options={kbOptions}
        selected={kbIds}
        onChange={(v) => void applyKbIds(v)}
        searchPlaceholder="搜索知识库"
        emptyText="暂无可用知识库"
      />
      <BudgetPicker />
    </div>
  )
}
