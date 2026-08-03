import {useInput, type Key} from 'ink'

export function useKeyInput(
  handler: (input: string, key: Key) => void,
  options?: {isActive?: boolean},
): void {
  useInput((input, key) => {
    if (key.eventType !== 'release' && !/\[<\d+;\d+;\d+[Mm]/u.test(input)) handler(input, key)
  }, options)
}
