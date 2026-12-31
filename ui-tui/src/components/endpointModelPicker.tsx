import { Box, Text, useInput, useStdout } from '@hermes/ink'
import { fuzzyRank } from '@hermes/shared/fuzzy'
import type { EndpointModel, ModelEndpointResult } from '@hermes/shared/gateway-canonical'
import { useEffect, useRef, useState } from 'react'

import type { GatewayClient } from '../gatewayClient.js'
import { rpcErrorMessage } from '../lib/rpc.js'
import type { Theme } from '../theme.js'

import { modelPickerCommand } from './modelPicker.js'
import { OverlayHint, windowItems } from './overlayControls.js'
import { TextInput } from './textInput.js'

interface EndpointModelPickerProps {
  baseUrl?: string
  gw: GatewayClient
  maxWidth: number
  onCancel: () => void
  onSelect: (value: string) => void
  provider?: string
  sessionId: string
  t: Theme
}

function advertisedLimits(model: EndpointModel): string {
  return [
    model.context_length && `${model.context_length.toLocaleString()} context`,
    model.max_completion_tokens && `${model.max_completion_tokens.toLocaleString()} max output`,
    model.supported_parameters?.join(', ')
  ]
    .filter(Boolean)
    .join(' · ')
}

export function EndpointModelPicker({
  baseUrl,
  gw,
  maxWidth,
  onCancel,
  onSelect,
  provider,
  sessionId,
  t
}: EndpointModelPickerProps) {
  const [catalog, setCatalog] = useState<ModelEndpointResult | null>(null)
  const [url, setUrl] = useState(baseUrl ?? '')
  const [urlInput, setUrlInput] = useState('')
  const [refresh, setRefresh] = useState(0)
  const [error, setError] = useState('')
  const [filter, setFilter] = useState('')
  const [cursor, setCursor] = useState(0)
  const saving = useRef(false)
  const mounted = useRef(false)
  const { stdout } = useStdout()
  const width = Math.min(90, maxWidth)

  useEffect(() => {
    if (!url) {
      return
    }

    mounted.current = true
    let current = true
    setCatalog(null)
    setError('')
    gw.request<ModelEndpointResult>('model.endpoint', {
      base_url: url,
      ...(provider ? { provider } : {}),
      session_id: sessionId
    }).then(
      result => {
        if (current) {
          setCatalog(result)
        }
      },
      (err: unknown) => {
        if (current) {
          setError(rpcErrorMessage(err))
        }
      }
    )

    return () => {
      current = false
      mounted.current = false
    }
  }, [gw, provider, refresh, sessionId, url])

  const models = catalog?.models ?? []
  const matches = filter ? fuzzyRank(models, filter, model => model.id).map(row => row.item) : models
  const { items, offset } = windowItems(matches, cursor, Math.max(1, Math.min(12, (stdout?.rows ?? 24) - 9)))
  const hint = 'Ctrl+R refresh · Esc back'

  function save(model: EndpointModel) {
    if (!catalog || saving.current) {
      return
    }

    saving.current = true
    setError('')
    gw.request<ModelEndpointResult>('model.endpoint', {
      base_url: catalog.base_url,
      model,
      ...(provider ? { provider } : {}),
      session_id: sessionId
    })
      .then(result => {
        if (mounted.current && result?.provider) {
          onSelect(modelPickerCommand(model.id, result.provider, false))
        }
      })
      .catch((err: unknown) => {
        if (mounted.current) {
          setError(rpcErrorMessage(err))
        }
      })
      .finally(() => {
        saving.current = false
      })
  }

  useInput((ch, key) => {
    if (key.escape) {
      if (!baseUrl && url && !saving.current) {
        setUrl('')

        return
      }

      return onCancel()
    }

    if (!url || saving.current) {
      return
    }

    if (key.ctrl && ch === 'r') {
      setCursor(0)
      setRefresh(value => value + 1)

      return
    }

    if (key.upArrow) {
      return setCursor(i => Math.max(0, i - 1))
    }

    if (key.downArrow) {
      return setCursor(i => Math.min(Math.max(0, matches.length - 1), i + 1))
    }

    if (key.return && matches[cursor]) {
      return save(matches[cursor])
    }

    if (key.backspace || key.delete) {
      setFilter(value => value.slice(0, -1))
      setCursor(0)
    } else if (ch && !key.ctrl && !key.meta) {
      setFilter(value => value + ch)
      setCursor(0)
    }
  })

  if (!url) {
    return (
      <Box flexDirection="column" width={width}>
        <Text bold>New endpoint</Text>
        <TextInput
          columns={width}
          onChange={setUrlInput}
          onSubmit={value => setUrl(value.trim())}
          placeholder="http://localhost:8000/v1"
          value={urlInput}
        />
        <OverlayHint t={t}>Enter browse models · Esc back</OverlayHint>
      </Box>
    )
  }

  return (
    <Box flexDirection="column" width={width}>
      <Text bold wrap="truncate-end">
        {catalog?.base_url ?? url}
      </Text>
      {error && <Text color={t.color.error}>{error}</Text>}
      {!catalog && !error && <Text>Loading endpoint models…</Text>}
      {catalog && !models.length && <Text>The endpoint returned no models.</Text>}
      {filter && <OverlayHint t={t}>{filter}</OverlayHint>}
      {models.length > 0 && !matches.length && <Text>No matching models.</Text>}
      {items.map((model, i) => (
        <Text bold={offset + i === cursor} key={model.id} wrap="truncate-end">
          {offset + i === cursor ? '❯ ' : '  '}
          {model.id}
        </Text>
      ))}
      {matches[cursor] && <OverlayHint t={t}>{advertisedLimits(matches[cursor])}</OverlayHint>}
      <OverlayHint t={t}>
        {models.length ? `Type to filter · ↑↓ select · Enter save and use here · ${hint}` : hint}
      </OverlayHint>
    </Box>
  )
}
