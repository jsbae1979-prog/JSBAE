/** Use verified channel metadata first, and keep old channel IDs distinguishable. */
export function youtubeChannelName(channel: {
  channel_title?: string; channel_handle?: string; channel_id?: string;
  label?: string; identity?: string;
}) {
  const name = channel.channel_title?.trim() || channel.label?.trim() || "";
  const handle = channel.channel_handle?.trim();
  const identity = handle || channel.channel_id || channel.identity || "";
  if (name && identity && !name.toLowerCase().includes(identity.toLowerCase())) return name + " · " + identity;
  return name || identity || "YouTube 채널";
}
