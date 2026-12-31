import { PassThrough } from 'node:stream'

import { renderSync } from '@hermes/ink'
import { TUI_SESSION_MODEL_FLAG } from '@hermes/shared/slash-input'
import type { ReactElement } from 'react'
import { expect, it, vi } from 'vitest'

import { EndpointModelPicker } from '../components/endpointModelPicker.js'
import { ModelPicker } from '../components/modelPicker.js'
import type { GatewayClient } from '../gatewayClient.js'
import { DEFAULT_THEME } from '../theme.js'

const url = 'http://localhost:8000/v1'
const provider = 'team'

function mount(element: ReactElement) {
  const stdin = Object.assign(new PassThrough(), { isTTY: true, ref: vi.fn(), setRawMode: vi.fn(), unref: vi.fn() })
  const stdout = Object.assign(new PassThrough(), { columns: 100, isTTY: false, rows: 30 })
  let output = ''
  stdout.on('data', (chunk: Buffer) => {
    output += chunk.toString()
  })
  const instance = renderSync(element, {
    patchConsole: false,
    stderr: new PassThrough() as unknown as NodeJS.WriteStream,
    stdin: stdin as unknown as NodeJS.ReadStream,
    stdout: stdout as unknown as NodeJS.WriteStream
  })

  return {
    instance,
    key: (input: string) => stdin.write(input),
    visible: (text: string) => vi.waitFor(() => expect(output).toContain(text))
  }
}

it('refreshes a configured endpoint and switches to the chosen model for this thread', async () => {
  let refreshes = 0

  const request = vi.fn(async (method: string, params: { model?: { id: string } }) => {
    if (method === 'model.options') {
      return {
        providers: [
          { api_url: url, is_current: true, is_user_defined: true, models: ['saved'], name: 'Team', slug: provider }
        ]
      }
    }

    if (params.model) {
      return { base_url: url, provider: 'custom:team' }
    }

    return { base_url: url, models: [{ id: ++refreshes === 1 ? 'first-list' : 'fresh-model' }] }
  })

  const gw = { request, on: vi.fn(), off: vi.fn() } as unknown as GatewayClient
  const onEndpoint = vi.fn()
  const onSelect = vi.fn()
  const props = { gw, maxWidth: 90, onCancel: vi.fn(), onSelect, sessionId: 'thread', t: DEFAULT_THEME }
  const { instance, key, visible } = mount(<ModelPicker {...props} onEndpoint={onEndpoint} />)

  try {
    await visible('Team')
    key('\r')
    await visible('Refresh endpoint')
    key('\r')
    await vi.waitFor(() => expect(onEndpoint).toHaveBeenCalledWith(url, provider))

    instance.rerender(<EndpointModelPicker {...props} baseUrl={url} provider={provider} />)
    await visible('first-list')
    key('\u0012')
    await visible('fresh-model')
    key('\r')
    await vi.waitFor(() =>
      expect(onSelect).toHaveBeenCalledWith(`fresh-model --provider custom:team ${TUI_SESSION_MODEL_FLAG}`)
    )
    expect(request).toHaveBeenLastCalledWith('model.endpoint', {
      base_url: url,
      model: { id: 'fresh-model' },
      provider,
      session_id: 'thread'
    })
  } finally {
    instance.unmount()
  }
})

it('offers New endpoint and browses a URL entered in the picker', async () => {
  const request = vi.fn(async (method: string) =>
    method === 'model.options' ? { providers: [] } : { base_url: url, models: [{ id: 'local-model' }] }
  )

  const gw = { request, on: vi.fn(), off: vi.fn() } as unknown as GatewayClient
  const onEndpoint = vi.fn()
  const props = { gw, maxWidth: 90, onCancel: vi.fn(), onSelect: vi.fn(), sessionId: 'thread', t: DEFAULT_THEME }
  const { instance, key, visible } = mount(<ModelPicker {...props} onEndpoint={onEndpoint} />)

  try {
    await visible('+ New endpoint')
    key('\r')
    await vi.waitFor(() => expect(onEndpoint).toHaveBeenCalledWith())

    instance.rerender(<EndpointModelPicker {...props} />)
    await visible('Enter browse models')
    key(url)
    key('\r')
    await visible('local-model')
    expect(request).toHaveBeenLastCalledWith('model.endpoint', {
      base_url: url,
      session_id: 'thread'
    })
  } finally {
    instance.unmount()
  }
})
