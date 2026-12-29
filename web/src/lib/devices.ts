/**
 * Devices and their logins: a device is one installation of the CLI on a computer, a login the result of one
 * `tempa login` there. tempa-api groups them; an older one lists every login as a device without `logins`. Pure.
 */
import type { Device, DeviceLogin } from "./api-types";

/** The logins shown beneath a device: not revoked and seen lately. */
export function activeLogins(device: Device): DeviceLogin[] {
  return (device.logins ?? []).filter((login) => login.active);
}

/** The devices with an active login, and the others (the API's `stale`), each in the order they came. */
export function byActivity<T extends Device>(devices: readonly T[]): { active: T[]; inactive: T[] } {
  return { active: devices.filter((d) => !d.stale), inactive: devices.filter((d) => d.stale) };
}

/** The first `limit` devices of a short list, the active ones before the others. */
export function firstDevices<T extends Device>(devices: readonly T[], limit: number): T[] {
  const { active, inactive } = byActivity(devices);
  return [...active, ...inactive].slice(0, limit);
}

/** Every login a revoke of the device should end: the ones on it that are not revoked yet. */
export function loginsToEnd(device: Device): string[] {
  return (device.logins ?? []).filter((login) => !login.revoked_at).map((login) => login.id);
}
