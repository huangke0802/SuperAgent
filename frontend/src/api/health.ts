export type ReadyResponse = {
  code: string
  message: string
  data: { status: string; database: string }
  request_id: string
}

export type ReadyResult = {
  response: Response
  body: ReadyResponse | null
}

export async function fetchReady(signal?: AbortSignal): Promise<ReadyResult> {
  const response = await fetch('/api/v1/health/ready', {
    headers: { Accept: 'application/json' },
    signal,
  })
  let body: ReadyResponse | null = null
  try {
    body = (await response.json()) as ReadyResponse
  } catch {
    body = null
  }
  return { response, body }
}
