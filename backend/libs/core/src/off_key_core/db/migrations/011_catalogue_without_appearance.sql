-- Catalogue entities no longer carry an icon or colour: the appearance of
-- brokers, devices, readings and collections, the collection colour and the
-- topic appearances are dropped from the saved catalogue, its revisions and
-- the collection runtime's copy.
CREATE FUNCTION pg_temp.catalogue_without_appearance(document jsonb) RETURNS jsonb
LANGUAGE sql IMMUTABLE AS $$
  SELECT COALESCE(jsonb_object_agg(
    entry.key,
    CASE
      WHEN entry.key IN ('connections', 'brokers', 'devices', 'streams', 'readings', 'groups')
        AND jsonb_typeof(entry.value) = 'array'
      THEN COALESCE((
        SELECT jsonb_agg(item.value - 'appearance' - 'color' ORDER BY item.position)
        FROM jsonb_array_elements(entry.value) WITH ORDINALITY AS item(value, position)
      ), '[]'::jsonb)
      ELSE entry.value
    END
  ), '{}'::jsonb)
  FROM jsonb_each(document) AS entry
  WHERE entry.key <> 'topic_appearances'
$$;

UPDATE system_configuration
SET document = pg_temp.catalogue_without_appearance(document);

UPDATE system_revisions
SET document = pg_temp.catalogue_without_appearance(document);

UPDATE system_collection_configuration
SET document = jsonb_set(
  document, '{document}', pg_temp.catalogue_without_appearance(document -> 'document')
)
WHERE jsonb_typeof(document -> 'document') = 'object';
