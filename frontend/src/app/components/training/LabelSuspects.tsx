import { DatasetSecurityReport } from '../../api';

export function LabelSuspects({ report }: { report: DatasetSecurityReport }) {
  const suspects = report.label_suspects ?? [];
  return (
    <section className="rounded-lg border border-border bg-card p-6 space-y-4">
      <div className="flex items-center justify-between gap-3">
        <h3 className="text-foreground">Suspect Labels</h3>
        {suspects.length > 0 && (
          <span className="font-mono text-xs text-muted-foreground">
            {suspects.length} of {report.label_suspect_count} shown
          </span>
        )}
      </div>
      <p className="text-sm text-muted-foreground">
        {!report.label_check_available
          ? report.label_check_message || 'Upload the dataset again to check its labels.'
          : suspects.length
            ? 'These images look more like another class. Many can be correct, so check each one.'
            : 'No label disagrees with similar images. This does not prove that every label is right.'}
      </p>
      {suspects.length > 0 && (
        <ul className="grid max-h-[420px] grid-cols-2 gap-3 overflow-y-auto pr-1 md:grid-cols-4">
          {suspects.map((item) => (
            <li key={item.relative_path} className="rounded-lg border border-border/70 bg-background/30 p-3">
              <img
                src={item.preview_url}
                alt={`${item.filename}, labelled ${item.class_name}`}
                loading="lazy"
                className="mx-auto h-24 rounded object-contain"
              />
              <p className="mt-2 truncate font-mono text-xs text-muted-foreground">{item.filename}</p>
              <p className="text-sm text-foreground">
                Labelled {item.class_name}
                <br />
                Looks like {item.suggested_class} ({Math.round(item.neighbor_agreement * 100)}%)
              </p>
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}
