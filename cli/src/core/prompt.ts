import {emitKeypressEvents} from 'node:readline'
import {createInterface} from 'node:readline/promises'

export async function promptText(label: string): Promise<string> {
  const readline = createInterface({input: process.stdin, output: process.stdout})
  try {
    return (await readline.question(label)).trim()
  } finally {
    readline.close()
  }
}

export function promptSecret(label: string): Promise<string> {
  if (!process.stdin.isTTY) throw new Error('密码只能在交互终端中输入')
  return new Promise((resolve, reject) => {
    let value = ''
    process.stdout.write(label)
    emitKeypressEvents(process.stdin)
    process.stdin.setRawMode(true)
    process.stdin.resume()

    const finish = (error?: Error) => {
      process.stdin.off('keypress', onKeypress)
      process.stdin.setRawMode(false)
      process.stdin.pause()
      process.stdout.write('\n')
      if (error) reject(error)
      else resolve(value)
    }
    const onKeypress = (input: string, key: {name?: string; ctrl?: boolean}) => {
      if (key.ctrl && key.name === 'c') return finish(new Error('已取消登录'))
      if (key.name === 'return' || key.name === 'enter') return finish()
      if (key.name === 'backspace') {
        if (value) {
          value = value.slice(0, -1)
          process.stdout.write('\b \b')
        }
        return
      }
      if (!key.ctrl && input && !/\p{Cc}/u.test(input)) {
        value += input
        process.stdout.write('•')
      }
    }
    process.stdin.on('keypress', onKeypress)
  })
}
