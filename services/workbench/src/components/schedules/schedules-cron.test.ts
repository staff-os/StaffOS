import { describe, expect, it } from 'vitest'
import {
  buildIntervalCron,
  buildRepeatCron,
  cronToHuman,
  parseCron,
} from './schedules-dialog'

describe('buildRepeatCron', () => {
  it('builds a daily cron when no weekday is selected', () => {
    expect(buildRepeatCron('09:00', [])).toBe('0 9 * * *')
  })

  it('builds a daily cron when all 7 weekdays are selected', () => {
    expect(buildRepeatCron('09:30', [0, 1, 2, 3, 4, 5, 6])).toBe('30 9 * * *')
  })

  it('builds a weekday-list cron with days sorted', () => {
    expect(buildRepeatCron('18:05', [5, 1, 3])).toBe('5 18 * * 1,3,5')
  })
})

describe('buildIntervalCron', () => {
  it('builds an every-N-hours cron', () => {
    expect(buildIntervalCron(4)).toBe('0 */4 * * *')
  })
})

describe('parseCron', () => {
  it('round-trips a daily cron', () => {
    expect(parseCron('0 9 * * *')).toEqual({ mode: 'repeat', time: '09:00', days: [] })
  })

  it('round-trips a weekday-list cron', () => {
    expect(parseCron('5 18 * * 1,3,5')).toEqual({ mode: 'repeat', time: '18:05', days: [1, 3, 5] })
  })

  it('normalizes cron dow 7 to Sunday (0)', () => {
    expect(parseCron('0 8 * * 7')).toEqual({ mode: 'repeat', time: '08:00', days: [0] })
  })

  it('round-trips an interval cron', () => {
    expect(parseCron('0 */6 * * *')).toEqual({ mode: 'interval', hours: 6 })
  })

  it('returns null for expressions the form cannot represent', () => {
    expect(parseCron('0 9 1 * *')).toBeNull() // day-of-month schedule
    expect(parseCron('*/15 * * * *')).toBeNull() // minute steps
    expect(parseCron('0 9 * * 1-5')).toBeNull() // dow range syntax
    expect(parseCron('bogus')).toBeNull()
  })
})

describe('cronToHuman', () => {
  it('describes daily / weekly / interval crons', () => {
    expect(cronToHuman('0 9 * * *')).toBe('每天 09:00')
    expect(cronToHuman('30 18 * * 1,5')).toBe('周一、周五 18:30')
    expect(cronToHuman('0 */4 * * *')).toBe('每 4 小时')
  })

  it('orders Sunday (0) after the other weekdays', () => {
    expect(cronToHuman('0 9 * * 0,6')).toBe('周六、周日 09:00')
  })

  it('falls back to the raw expression when unparseable', () => {
    expect(cronToHuman('0 9 1 * *')).toBe('0 9 1 * *')
  })
})
