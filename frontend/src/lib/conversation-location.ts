const uuid = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;
export function sessionFromSearch(search: string): string | undefined {
  const value = new URLSearchParams(search).get("session_id");
  return value && uuid.test(value) ? value : undefined;
}
export function conversationHref(sessionId?: string): string {
  return sessionId && uuid.test(sessionId) ? `/?session_id=${encodeURIComponent(sessionId)}` : "/";
}
export function experiencesHref(sessionId?: string): string {
  return sessionId && uuid.test(sessionId) ? `/experiences?session_id=${encodeURIComponent(sessionId)}` : "/experiences";
}
