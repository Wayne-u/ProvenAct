import type {ReadStream, WriteStream} from 'node:tty'

export function removeKittyResponse(value: string): {supported: boolean; remaining: string} {
  const start = value.indexOf('\u001b[?')
  const end = start < 0 ? -1 : value.indexOf('u', start + 3)
  if (end < 0 || !/^\d+$/u.test(value.slice(start + 3, end))) return {supported: false, remaining: value}
  return {
    supported: true,
    remaining: value.slice(0, start) + value.slice(end + 1),
  }
}

export function detectKittyKeyboard(stdin: ReadStream, stdout: WriteStream, timeout = 200): Promise<boolean> {
  return new Promise((resolve) => {
    const wasRaw = stdin.isRaw
    const wasPaused = stdin.isPaused()
    let buffered = ''
    const finish = (supported: boolean) => {
      clearTimeout(timer)
      stdin.off('data', receive)
      if (!wasRaw) stdin.setRawMode(false)
      if (wasPaused) stdin.pause()
      const {remaining} = removeKittyResponse(buffered)
      if (remaining) stdin.unshift(Buffer.from(remaining))
      resolve(supported)
    }
    const receive = (chunk: Buffer | string) => {
      buffered += chunk.toString()
      if (removeKittyResponse(buffered).supported) finish(true)
    }
    stdin.setRawMode(true)
    stdin.on('data', receive)
    stdin.resume()
    const timer = setTimeout(() => finish(false), timeout)
    stdout.write('\u001b[?u')
  })
}
