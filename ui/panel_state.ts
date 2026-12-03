export type LiveConfig = {
  live_platform?: string
  live_room_ref?: string
  live_room_id?: number
  twitch_client_id?: string
  live_enabled?: boolean
  avatar_roast_enabled?: boolean
  avatar_analysis_enabled?: boolean
  danmaku_response_enabled?: boolean
  danmaku_filter_enabled?: boolean
  danmaku_filter_prefixes?: string
  live_support_events_enabled?: boolean
  warmup_hosting_enabled?: boolean
  idle_hosting_enabled?: boolean
  active_engagement_enabled?: boolean
  song_request_enabled?: boolean
  song_request_backend?: "playlist" | "bilibili_video"
  song_request_triggers?: string
  song_request_permission?: string
  song_request_cooldown_seconds?: number
  developer_tools_enabled?: boolean
  live_mode?: string
  activity_level?: string
  roast_strength?: string
  roast_once_per_uid?: boolean
  viewer_memory_enabled?: boolean
  audience_panel_enabled?: boolean
  audience_digest_enabled?: boolean
  entry_greet_enabled?: boolean
  entry_roast_enabled?: boolean
  follow_greet_enabled?: boolean
  like_greet_enabled?: boolean
  like_greet_min_count?: number
  like_greet_cross_viewer?: boolean
  viewer_context_limit?: number
  rate_limit_seconds?: number
  queue_limit?: number
  safety_auto_stop_enabled?: boolean
  dry_run?: boolean
  viewer_store_dir?: string
  content_filter_terms?: string
  stream_theme?: string
  stream_sub_theme?: string
  stream_goal?: string
  stream_columns?: string
  stream_avoid_topics?: string
}

export type DashboardState = {
  memory_target?: string
  memory_forget?: { available?: boolean; pending?: Array<{ uid: string; platform: string; target: string }> }
  config?: LiveConfig
  live_connection?: Record<string, any>
  store_enabled?: boolean
  viewer_store?: Record<string, any>
  safety?: Record<string, any>
  live_status?: Record<string, any>
  live_state?: Record<string, any>
  live_director_status?: Record<string, any>
  solo_test_readiness?: Record<string, any>
  modules?: Array<Record<string, any>>
  recent_profiles?: Array<Record<string, any>>
  recent_results?: Array<Record<string, any>>
  song_request?: {
    queue: Array<{ id: string; viewer: string; song: string }>
    current?: { id: string; viewer: string; song: string } | null
    requests: Array<Record<string, any>>
  }
  live_session?: Record<string, any>
  recent_sandbox_results?: Array<Record<string, any>>
  recent_audit?: Array<Record<string, any>>
  speech_explanation?: Record<string, any>
  live_explain?: Record<string, any>
  idle_hosting_status?: Record<string, any>
  active_engagement_status?: Record<string, any>
  health_rows?: Array<Record<string, any>>
}

export const configDefaults = {
  live_platform: "bilibili",
  live_room_ref: "",
  live_room_id: "0",
  twitch_client_id: "",
  douyin_cookie: "",
  douyin_uid: "",
  douyin_nickname: "",
  live_enabled: false,
  avatar_roast_enabled: true,
  avatar_analysis_enabled: true,
  danmaku_response_enabled: true,
  danmaku_filter_enabled: true,
  danmaku_filter_prefixes: "!\n！",
  content_filter_terms: "",
  live_support_events_enabled: true,
  warmup_hosting_enabled: true,
  idle_hosting_enabled: true,
  active_engagement_enabled: true,
  song_request_enabled: false,
  song_request_backend: "playlist",
  song_request_triggers: "点歌\n我想听\n来一首\n来首\n放一首\n放首\n求歌",
  song_request_permission: "anyone",
  song_request_cooldown_seconds: 30,
  developer_tools_enabled: false,
  live_mode: "co_stream",
  activity_level: "standard",
  roast_strength: "normal",
  roast_once_per_uid: true,
  viewer_memory_enabled: true,
  audience_panel_enabled: true,
  audience_digest_enabled: false,
  entry_greet_enabled: false,
  entry_roast_enabled: false,
  follow_greet_enabled: false,
  like_greet_enabled: false,
  like_greet_min_count: 5,
  like_greet_cross_viewer: false,
  viewer_context_limit: 6,
  rate_limit_seconds: "20",
  queue_limit: "5",
  safety_auto_stop_enabled: true,
  dry_run: false,
  viewer_store_dir: "",
  stream_theme: "",
  stream_sub_theme: "",
  stream_goal: "",
  stream_columns: "",
  stream_avoid_topics: "",
}

export const sandboxDefaults = {
  target: "",
  uid: "",
  nickname: "",
  avatar_url: "",
  danmaku_text: "",
}

export const presetViewer = {
  uid: "9000000000000001",
}

export type BiliAuthPhase = "idle" | "loading" | "authenticated" | "unauthenticated" | "unverified" | "error"

export type BiliAccountState = {
  phase: BiliAuthPhase
  uid: string
  username: string
  message: string
  logout_error?: string
}

export type BiliQrSession = {
  status: "qrcode_ready" | "waiting" | "scanning" | "confirming"
  qrcode_image: string
  message: string
}

export const INITIAL_BILI_ACCOUNT_STATE: BiliAccountState = {
  phase: "idle",
  uid: "",
  username: "",
  message: "",
}

export const ACTIVE_BILI_QR_STATUSES = ["qrcode_ready", "waiting", "scanning", "confirming"] as const

export function isActiveBiliQrStatus(status: unknown): status is BiliQrSession["status"] {
  return typeof status === "string" && (ACTIVE_BILI_QR_STATUSES as readonly string[]).includes(status)
}

export function normalizeBiliAccountResult(result: any): BiliAccountState {
  const payload = result && typeof result === "object" ? result : {}
  const authenticated =
    payload.logged_in === true ||
    payload.auth_state === "authenticated" ||
    payload.status === "done" ||
    payload.status === "already_logged_in"
  const phase: BiliAuthPhase = authenticated
    ? "authenticated"
    : payload.auth_state === "unverified"
      ? "unverified"
      : "unauthenticated"
  return {
    phase,
    uid: String(payload.uid || ""),
    username: String(payload.username || ""),
    message: String(payload.message || ""),
    ...(payload.logout_error ? { logout_error: String(payload.logout_error) } : {}),
  }
}
