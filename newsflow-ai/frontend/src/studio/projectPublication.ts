type PublishedProject = { publishedAt?: string; publishedPlatforms?: string[] };

export function publicationLabel(project: PublishedProject) {
  const names: Record<string, string> = { instagram: "Instagram", facebook: "Facebook", youtube: "YouTube", tiktok: "TikTok" };
  return project.publishedPlatforms?.length
    ? "게시 완료 · " + project.publishedPlatforms.map(platform => names[platform] ?? platform).join(" · ")
    : "";
}

export function recentCards<T extends PublishedProject>(projects: T[], compact: boolean) {
  const cards = projects.slice(0, compact ? 4 : 12);
  if (!compact || cards.length < 4) return cards;
  const latest = projects.filter(project => project.publishedAt).reduce<T | undefined>(
    (current, project) => !current || Date.parse(project.publishedAt!) > Date.parse(current.publishedAt!) ? project : current,
    undefined,
  );
  if (latest && !cards.includes(latest)) cards[cards.length - 1] = latest;
  return cards;
}
