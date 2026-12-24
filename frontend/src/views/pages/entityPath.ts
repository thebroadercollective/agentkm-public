/** Where an entity opens: its published page, else the plain list of what the documents say about it. */
export function entityPath(entity: { entity_id: string; page_id: string | null }): string {
  return entity.page_id
    ? `/pages/${encodeURIComponent(entity.page_id)}`
    : `/entities/${encodeURIComponent(entity.entity_id)}`;
}
