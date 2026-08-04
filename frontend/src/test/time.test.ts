import { describe, expect, it } from 'vitest'
import { apiTimestamp } from '../shared/time'

describe('apiTimestamp', () => {
  it('reads timezone-less API timestamps as UTC', () => {
    expect(apiTimestamp('2026-08-04T11:00:00')).toBe(Date.parse('2026-08-04T11:00:00Z'))
  })

  it('preserves explicit timezone offsets', () => {
    expect(apiTimestamp('2026-08-04T19:00:00+08:00')).toBe(Date.parse('2026-08-04T19:00:00+08:00'))
  })
})
