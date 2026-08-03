import {describe, expect, it} from 'vitest'

import {removeKittyResponse} from './terminalCapabilities.js'

describe('terminal capability negotiation', () => {
  it('removes the Kitty response without dropping adjacent user input', () => {
    expect(removeKittyResponse(`a\u001b[?9ub`)).toEqual({supported: true, remaining: 'ab'})
  })

  it('leaves ordinary keyboard input untouched', () => {
    expect(removeKittyResponse('\u001b[A')).toEqual({supported: false, remaining: '\u001b[A'})
  })
})
