/** Admin notification settings helpers (client-side validation). */

const EMAIL_RE = /^[^\s@]+@[^\s@]+\.[^\s@]+$/i;

export type NotificationSettings = {
  events: { new_order: { enabled: boolean } };
  recipients: string[];
};

export function normalizeEmailInput(raw: string): string {
  return (raw || '').trim().toLowerCase();
}

export function validateEmailInput(raw: string): string | null {
  const value = normalizeEmailInput(raw);
  if (!value) return 'Введіть email-адресу';
  if (!EMAIL_RE.test(value)) return 'Невірний формат email';
  return null;
}

/** Returns normalized unique recipients or throws with a Ukrainian message. */
export function normalizeRecipientList(recipients: string[]): string[] {
  const seen = new Set<string>();
  const out: string[] = [];
  for (const raw of recipients) {
    const err = validateEmailInput(raw);
    if (err) throw new Error(err);
    const email = normalizeEmailInput(raw);
    if (seen.has(email)) throw new Error(`Дублікат email: ${email}`);
    seen.add(email);
    out.push(email);
  }
  return out;
}

export function canSendNotifications(settings: NotificationSettings): boolean {
  return settings.events.new_order.enabled && settings.recipients.length > 0;
}
