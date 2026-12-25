import { Fragment, useEffect, useMemo, useState, useRef, type RefObject } from 'react';
import { Upload, Image as ImageIcon, CheckCircle2, XCircle, AlertCircle, ChevronDown, ChevronUp, Shield, Settings as SettingsIcon, LogOut, Menu, X, TrendingUp, FileCheck, Activity, Zap, Database, Lock, BarChart3, PlayCircle, Download, RefreshCw, History, PanelLeftClose, PanelLeftOpen } from 'lucide-react';
import { ThemeToggle } from './ThemeToggle';
import { Wordmark } from './brand/Wordmark';
import {
  apiInference,
  apiUploadDataset,
  apiListDatasets,
  apiStartTraining,
  apiListJobs,
  apiGetJob,
  apiListModels,
  apiGetDriftTelemetry,
  AnalysisResult,
  DriftEvent,
  DriftSummary,
  SampleImage,
  SupportedModel,
  DatasetSummary,
  DatasetSecurityReport,
  TrainingJob,
  TrainingModel,
} from '../api';
import { DashboardOverview } from './DashboardOverview';
import { SecurityLogsPanel } from './SecurityLogsPanel';
import { DatasetSecurityReportCard } from './training/DatasetSecurityReport';
import { FlaggedSamplesGrid } from './training/FlaggedSamplesGrid';
import { LabelSuspects } from './training/LabelSuspects';
import { ChartContainer, ChartTooltip, ChartTooltipContent } from './ui/chart';
import { Bar, BarChart, CartesianGrid, Cell, Legend, Line, LineChart, Scatter, ScatterChart, XAxis, YAxis } from 'recharts';

interface DashboardProps {
  username: string;
  sampleImages: SampleImage[];
  supportedModels: SupportedModel[];
  maxDatasetUploadMb: number;
  maxModelUploadMb: number;
  onLogout: () => void | Promise<void>;
  onNavigateToSettings: () => void;
}

type PipelineStage = {
  id: number;
  name: string;
  status: 'pending' | 'running' | 'success' | 'warning' | 'error';
  message?: string;
  progress?: number;
  duration?: string;
};

type AuditEntry = {
  id: number;
  timestamp?: string;
  action: string;
  status: 'info' | 'success' | 'warning' | 'error';
  details?: string;
};

type MetricPoint = {
  epoch: number;
  trainLoss?: number | null;
  valLoss?: number | null;
  trainAccuracy?: number | null;
  valAccuracy?: number | null;
  precision?: number | null;
  recall?: number | null;
  f1?: number | null;
  epochDuration?: number | null;
};

type LineMetricKey = Exclude<keyof MetricPoint, 'epoch' | 'epochDuration'>;

type LineSeries = {
  key: LineMetricKey;
  name?: string;
};

const toNumber = (value: unknown) => {
  if (value === null || value === undefined || value === '') {
    return null;
  }
  const num = Number(value);
  return Number.isFinite(num) ? num : null;
};

const formatTrainingTimestamp = (value?: string) => {
  if (!value) return 'N/A';
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return value;

  const day = String(date.getDate()).padStart(2, '0');
  const month = String(date.getMonth() + 1).padStart(2, '0');
  const year = date.getFullYear();
  const time = date.toLocaleTimeString('en-US', {
    hour: '2-digit',
    minute: '2-digit',
    hour12: true,
  });

  return `${day}-${month}-${year}, ${time}`;
};

export function Dashboard({
  username,
  sampleImages,
  supportedModels,
  maxDatasetUploadMb,
  maxModelUploadMb,
  onLogout,
  onNavigateToSettings,
}: DashboardProps) {
  const [selectedFile, setSelectedFile] = useState<File | null>(null);
  const [selectedSample, setSelectedSample] = useState<string>('');
  const [filePreviewUrl, setFilePreviewUrl] = useState<string | null>(null);
  const [selectedModelFile, setSelectedModelFile] = useState<File | null>(null);
  const [activeSection, setActiveSection] = useState<'dashboard' | 'inference' | 'training' | 'monitoring' | 'logs'>('inference');
  const [isInputPanelOpen, setIsInputPanelOpen] = useState(true);
  const [isMobileMenuOpen, setIsMobileMenuOpen] = useState(false);
  const [isAnalyzing, setIsAnalyzing] = useState(false);
  const [expandedStage, setExpandedStage] = useState<number | null>(null);
  const [backendResult, setBackendResult] = useState<AnalysisResult | null>(null);
  const [message, setMessage] = useState<string>('');
  const [messageType, setMessageType] = useState<'success' | 'error' | ''>('');
  const [dashboardRefreshToken, setDashboardRefreshToken] = useState(0);
  const fileInputRef = useRef<HTMLInputElement>(null);
  const modelInputRef = useRef<HTMLInputElement>(null);
  const datasetInputRef = useRef<HTMLInputElement>(null);
  const trainingLogRef = useRef<HTMLDivElement>(null);
  const inferenceErrorRef = useRef<HTMLDivElement>(null);
  const trainingErrorRef = useRef<HTMLDivElement>(null);
  const driftErrorRef = useRef<HTMLDivElement>(null);
  const [isLogPinned, setIsLogPinned] = useState(true);
  const [activeError, setActiveError] = useState<string>('');

  const [pipelineStages, setPipelineStages] = useState<PipelineStage[]>([
    { id: 1, name: 'Authentication', status: 'pending', progress: 0 },
    { id: 2, name: 'Rate Limiting', status: 'pending', progress: 0 },
    { id: 3, name: 'Input Validation', status: 'pending', progress: 0 },
    { id: 4, name: 'Weight Inspection', status: 'pending', progress: 0 },
    { id: 5, name: 'Behavioral Analysis', status: 'pending', progress: 0 },
    { id: 6, name: 'Signature Scanning', status: 'pending', progress: 0 },
    { id: 7, name: 'Anomaly Detection', status: 'pending', progress: 0 },
    { id: 8, name: 'Risk Assessment', status: 'pending', progress: 0 },
    { id: 9, name: 'Report Generation', status: 'pending', progress: 0 },
  ]);

  const [auditLog, setAuditLog] = useState<AuditEntry[]>([]);

  const [samples, setSamples] = useState(
    sampleImages.map((item) => ({ value: item.name, label: item.name, url: item.url }))
  );

  useEffect(() => {
    setSamples(sampleImages.map((item) => ({ value: item.name, label: item.name, url: item.url })));
  }, [sampleImages]);

  useEffect(() => {
    if (supportedModels.length && !supportedModels.find((model) => model.id === trainingConfig.model_type)) {
      setTrainingConfig((prev) => ({ ...prev, model_type: supportedModels[0].id }));
    }
  }, [supportedModels]);

  const loadTrainingOverview = async () => {
    try {
      const [datasetsRes, jobsRes, modelsRes] = await Promise.all([
        apiListDatasets(),
        apiListJobs(),
        apiListModels(),
      ]);

      if (datasetsRes.ok && datasetsRes.datasets) {
        setDatasets(datasetsRes.datasets);
        if (!selectedDatasetId && datasetsRes.datasets.length) {
          setSelectedDatasetId(datasetsRes.datasets[0].dataset_id);
        }
      }

      if (jobsRes.ok && jobsRes.jobs) {
        setTrainingJobs(jobsRes.jobs);
      }

      if (modelsRes.ok && modelsRes.models) {
        setModels(modelsRes.models);
      }
    } catch (_error) {
      setTrainingError('Unable to load training resources from the backend.');
    }
  };

  const [datasets, setDatasets] = useState<DatasetSummary[]>([]);
  const [models, setModels] = useState<TrainingModel[]>([]);
  const [trainingJobs, setTrainingJobs] = useState<TrainingJob[]>([]);
  const [activeJobId, setActiveJobId] = useState<string | null>(null);
  const [activeJob, setActiveJob] = useState<TrainingJob | null>(null);
  const [datasetFile, setDatasetFile] = useState<File | null>(null);
  const [trainingMessage, setTrainingMessage] = useState<string>('');
  const [trainingError, setTrainingError] = useState<string>('');
  const [isDatasetUploading, setIsDatasetUploading] = useState(false);
  const [isTrainingStarting, setIsTrainingStarting] = useState(false);
  const [trainingConfig, setTrainingConfig] = useState({
    model_type: supportedModels[0]?.id || 'efficientnet-b0',
    epochs: 5,
    batch_size: 16,
    learning_rate: 0.001,
    freeze_backbone: false,
  });
  const [selectedDatasetId, setSelectedDatasetId] = useState<string>('');
  const [securityOverride, setSecurityOverride] = useState(false);
  const [latestSecurityReport, setLatestSecurityReport] = useState<DatasetSecurityReport | null>(null);
  const [driftEvents, setDriftEvents] = useState<DriftEvent[]>([]);
  const [driftSummary, setDriftSummary] = useState<DriftSummary | null>(null);
  const [driftError, setDriftError] = useState<string>('');
  const [isDriftLoading, setIsDriftLoading] = useState(false);
  const [projectionMode, setProjectionMode] = useState<'pca' | 'tsne'>('pca');

  useEffect(() => {
    void loadTrainingOverview();
  }, []);

  const loadDriftTelemetry = async () => {
    setIsDriftLoading(true);
    setDriftError('');
    try {
      const response = await apiGetDriftTelemetry();
      if (!response.ok) {
        setDriftError(response.message || 'Unable to load drift telemetry.');
      } else {
        setDriftEvents(response.events || []);
        setDriftSummary(response.summary || null);
      }
    } catch (_error) {
      setDriftError('Unable to load drift telemetry.');
    } finally {
      setIsDriftLoading(false);
    }
  };

  useEffect(() => {
    if (!activeJobId) {
      return;
    }

    let isMounted = true;
    const pollJob = async () => {
      const response = await apiGetJob(activeJobId);
      if (!isMounted) {
        return;
      }
      if (response.ok && response.job) {
        setActiveJob(response.job);
        setTrainingJobs((prev) => {
          const filtered = prev.filter((job) => job.job_id !== response.job?.job_id);
          return [response.job!, ...filtered];
        });
        if (['completed', 'failed', 'cancelled'].includes(response.job.status)) {
          setActiveJobId(null);
          void loadTrainingOverview();
        }
      }
    };

    void pollJob();
    const interval = window.setInterval(pollJob, 3000);
    return () => {
      isMounted = false;
      window.clearInterval(interval);
    };
  }, [activeJobId]);

  useEffect(() => {
    if (activeSection === 'monitoring') {
      void loadDriftTelemetry();
    }
  }, [activeSection]);

  useEffect(() => {
    const errorTargets: Partial<Record<typeof activeSection, { message: string; ref: RefObject<HTMLDivElement> }>> = {
      inference: messageType === 'error' && message ? { message, ref: inferenceErrorRef } : undefined,
      training: trainingError ? { message: trainingError, ref: trainingErrorRef } : undefined,
      monitoring: driftError ? { message: driftError, ref: driftErrorRef } : undefined,
    };
    const target = errorTargets[activeSection];
    if (!target?.message) {
      setActiveError('');
      return;
    }

    setActiveError(target.message);
    window.setTimeout(() => {
      target.ref.current?.scrollIntoView({ behavior: 'smooth', block: 'center' });
      target.ref.current?.focus({ preventScroll: true });
    }, 0);
  }, [activeSection, driftError, message, messageType, trainingError]);

  const handleFileChange = (e: React.ChangeEvent<HTMLInputElement>) => {
    if (e.target.files && e.target.files[0]) {
      setSelectedFile(e.target.files[0]);
      setSelectedSample('');
    }
  };

  const handleSampleSelect = (value: string) => {
    setSelectedSample(value);
    setSelectedFile(null);
    if (fileInputRef.current) {
      fileInputRef.current.value = '';
    }
  };

  const handleModelChange = (e: React.ChangeEvent<HTMLInputElement>) => {
    if (e.target.files && e.target.files[0]) {
      setSelectedModelFile(e.target.files[0]);
    }
  };

  // Live preview of the image queued for inference (uploaded file or sample).
  useEffect(() => {
    if (!selectedFile) {
      setFilePreviewUrl(null);
      return;
    }
    const url = URL.createObjectURL(selectedFile);
    setFilePreviewUrl(url);
    return () => URL.revokeObjectURL(url);
  }, [selectedFile]);

  const selectedSampleMeta = samples.find((s) => s.value === selectedSample) ?? null;
  const previewUrl = filePreviewUrl ?? selectedSampleMeta?.url ?? null;
  const previewName = selectedFile?.name ?? selectedSampleMeta?.label ?? null;
  const previewKind = selectedFile ? 'Uploaded file' : selectedSampleMeta ? 'Sample image' : null;

  const clearImageSelection = () => {
    setSelectedFile(null);
    setSelectedSample('');
    if (fileInputRef.current) {
      fileInputRef.current.value = '';
    }
  };

  const handleDatasetUpload = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!datasetFile) {
      setTrainingError('Please select a dataset ZIP to upload.');
      return;
    }

    setIsDatasetUploading(true);
    setTrainingError('');
    setTrainingMessage('');

    const response = await apiUploadDataset(datasetFile);
    if (!response.ok) {
      setTrainingError(response.message || 'Dataset upload failed.');
      setIsDatasetUploading(false);
      return;
    }

    setTrainingMessage('Dataset validated and security scanned.');
    setDatasetFile(null);
    if (response.dataset) {
      setDatasets((prev) => [response.dataset!, ...prev.filter((d) => d.dataset_id !== response.dataset?.dataset_id)]);
      setSelectedDatasetId(response.dataset.dataset_id);
      setLatestSecurityReport(response.security_report || response.dataset.poisoning_scan || null);
    }
    setIsDatasetUploading(false);
  };

  const handleTrainingStart = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!selectedDatasetId) {
      setTrainingError('Select a validated dataset before starting training.');
      return;
    }

    setIsTrainingStarting(true);
    setTrainingError('');
    setTrainingMessage('');

    const response = await apiStartTraining({
      dataset_id: selectedDatasetId,
      model_type: trainingConfig.model_type,
      epochs: trainingConfig.epochs,
      batch_size: trainingConfig.batch_size,
      learning_rate: trainingConfig.learning_rate,
      freeze_backbone: trainingConfig.freeze_backbone,
      security_override: securityOverride,
    });

    if (!response.ok || !response.job) {
      setTrainingError(response.message || 'Training could not be started.');
      if (response.security_report) {
        setLatestSecurityReport(response.security_report);
      }
      setIsTrainingStarting(false);
      return;
    }

    setTrainingMessage(response.security_message || 'Training job queued.');
    setActiveJobId(response.job.job_id);
    setActiveJob(response.job);
    setTrainingJobs((prev) => [response.job!, ...prev.filter((job) => job.job_id !== response.job?.job_id)]);
    setIsTrainingStarting(false);
  };

  const handleAnalyze = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!selectedFile && !selectedSample) {
      setMessageType('error');
      setMessage('Please upload an image or choose a sample image.');
      return;
    }

    setIsAnalyzing(true);
    setMessage('');
    setMessageType('');

    try {
      const formData = new FormData();
      if (selectedFile) {
        formData.append('image', selectedFile);
      }
      if (selectedSample) {
        formData.append('sample_image', selectedSample);
      }
      if (selectedModelFile) {
        formData.append('model', selectedModelFile);
      }

      const response = await apiInference(formData);

      if (response.sample_images?.length) {
        setSamples(response.sample_images.map((item: SampleImage) => ({ value: item.name, label: item.name, url: item.url })));
      }

      if (response.result?.pipeline_steps?.length) {
        setPipelineStages(
          response.result.pipeline_steps.map((step: any, idx: number) => ({
            id: idx + 1,
            name: step.title,
            status: step.status === 'pass' ? 'success' : step.status === 'warn' ? 'warning' : step.status === 'fail' ? 'error' : 'pending',
            progress: step.status === 'pending' ? 0 : 100,
            message: step.body,
          }))
        );
      }

      if (response.result?.audit_log?.length) {
        setAuditLog(
          response.result.audit_log.map((entry: any, idx: number) => ({
            id: idx + 1,
            action: entry.stage,
            details: entry.message,
            status: entry.decision === 'pass' ? 'success' : entry.decision === 'warn' ? 'warning' : 'error',
          }))
        );
      } else {
        setAuditLog([]);
      }

      if (response.result) {
        setBackendResult(response.result);
        setDashboardRefreshToken((token) => token + 1);
      }

      setMessageType(response.ok ? 'success' : 'error');
      setMessage(response.message || (response.ok ? 'Analysis completed.' : 'Analysis failed.'));
    } catch (_error) {
      setMessageType('error');
      setMessage('Failed to contact backend. Ensure Flask server is running.');
    } finally {
      setIsAnalyzing(false);
    }
  };

  const getStatusIcon = (status: string) => {
    switch (status) {
      case 'success':
        return <CheckCircle2 className="w-5 h-5 text-success" />;
      case 'warning':
        return <AlertCircle className="w-5 h-5 text-warning" />;
      case 'error':
        return <XCircle className="w-5 h-5 text-destructive" />;
      case 'running':
        return <div className="w-5 h-5 border-2 border-accent border-t-transparent rounded-full animate-spin" />;
      default:
        return <div className="w-5 h-5 rounded-full border-2 border-muted" />;
    }
  };

  const getAuditStatusColor = (status: string) => {
    switch (status) {
      case 'success':
        return 'bg-success/10 text-success';
      case 'warning':
        return 'bg-warning/10 text-warning';
      case 'error':
        return 'bg-destructive/10 text-destructive';
      default:
        return 'bg-muted/50 text-muted-foreground';
    }
  };

  const navItems = [
    { id: 'dashboard', label: 'Dashboard', icon: Activity },
    { id: 'inference', label: 'Inference', icon: Shield },
    { id: 'training', label: 'Training', icon: TrendingUp },
    { id: 'monitoring', label: 'Monitoring', icon: BarChart3 },
    { id: 'logs', label: 'Logs', icon: FileCheck },
  ];

  const activeTrainingJob = activeJob || trainingJobs[0] || null;
  const trainingMetrics = activeTrainingJob?.metrics;
  const chartData = useMemo<MetricPoint[]>(() => {
    if (!trainingMetrics) {
      return [];
    }
    const maxLen = Math.max(
      trainingMetrics.train_loss?.length || 0,
      trainingMetrics.val_loss?.length || 0,
      trainingMetrics.train_accuracy?.length || 0,
      trainingMetrics.val_accuracy?.length || 0,
      trainingMetrics.precision?.length || 0,
      trainingMetrics.recall?.length || 0,
      trainingMetrics.f1?.length || 0,
      trainingMetrics.epoch_durations?.length || 0,
    );

    return Array.from({ length: maxLen }, (_, idx) => ({
      epoch: idx + 1,
      trainLoss: toNumber(trainingMetrics.train_loss?.[idx]),
      valLoss: toNumber(trainingMetrics.val_loss?.[idx]),
      trainAccuracy: toNumber(trainingMetrics.train_accuracy?.[idx]),
      valAccuracy: toNumber(trainingMetrics.val_accuracy?.[idx]),
      precision: toNumber(trainingMetrics.precision?.[idx]),
      recall: toNumber(trainingMetrics.recall?.[idx]),
      f1: toNumber(trainingMetrics.f1?.[idx]),
      epochDuration: toNumber(trainingMetrics.epoch_durations?.[idx]),
    }));
  }, [trainingMetrics]);

  const metricSummary = useMemo(() => {
    if (!chartData.length) {
      return null;
    }
    const latest = chartData[chartData.length - 1];
    const numeric = (values: Array<number | null | undefined>) =>
      values.filter((value): value is number => typeof value === 'number' && Number.isFinite(value));
    const bestValAcc = Math.max(...numeric(chartData.map((item) => item.valAccuracy)), 0);
    const bestF1 = Math.max(...numeric(chartData.map((item) => item.f1)), 0);
    return {
      latestEpoch: latest.epoch,
      latestTrainLoss: latest.trainLoss ?? 0,
      latestValLoss: latest.valLoss ?? 0,
      bestValAcc,
      bestF1,
      latestEpochDuration: latest.epochDuration ?? 0,
    };
  }, [chartData]);

  const chartConfig = {
    trainLoss: { label: 'Train Loss', color: 'hsl(336 78% 62%)' },
    valLoss: { label: 'Val Loss', color: 'hsl(280 75% 64%)' },
    trainAccuracy: { label: 'Train Acc', color: 'hsl(150 70% 45%)' },
    valAccuracy: { label: 'Val Acc', color: 'hsl(195 85% 52%)' },
    precision: { label: 'Precision', color: 'hsl(88 70% 50%)' },
    recall: { label: 'Recall', color: 'hsl(32 90% 55%)' },
    f1: { label: 'F1', color: 'hsl(210 80% 60%)' },
    epochDuration: { label: 'Epoch (s)', color: 'hsl(262 65% 60%)' },
    count: { label: 'Count', color: 'hsl(165 75% 45%)' },
    driftScore: { label: 'Drift Score', color: 'hsl(200 85% 55%)' },
    driftAvg: { label: 'Rolling Avg', color: 'hsl(88 70% 50%)' },
    driftHigh: { label: 'High', color: 'hsl(12 85% 55%)' },
    driftMedium: { label: 'Medium', color: 'hsl(38 90% 55%)' },
    driftLow: { label: 'Low', color: 'hsl(150 70% 45%)' },
  };

  const classDistributionData = useMemo(() => {
    if (!selectedDatasetId) {
      return [];
    }
    const dataset = datasets.find((item) => item.dataset_id === selectedDatasetId);
    const dist = dataset?.class_distribution || {};
    return Object.entries(dist).map(([label, count]) => ({ label, count }));
  }, [datasets, selectedDatasetId]);

  const activeSecurityReport = useMemo(() => {
    if (latestSecurityReport) {
      return latestSecurityReport;
    }
    const dataset = datasets.find((item) => item.dataset_id === selectedDatasetId);
    return dataset?.poisoning_scan || null;
  }, [datasets, latestSecurityReport, selectedDatasetId]);

  const requiresSecurityOverride = activeSecurityReport?.training_decision === 'block';

  const classLabelSummary = useMemo(() => {
    const labels = backendResult?.class_names;
    if (!labels || !labels.length) {
      return 'ImageNet (1000 classes)';
    }
    if (labels.length <= 6) {
      return labels.join(', ');
    }
    return `${labels.slice(0, 6).join(', ')} (+${labels.length - 6} more)`;
  }, [backendResult]);

  const driftTimeline = useMemo(() => {
    if (!driftEvents.length) {
      return [];
    }
    const chronological = [...driftEvents].reverse();
    let rollingSum = 0;
    return chronological.map((event, idx) => {
      const score = event.score ?? 0;
      rollingSum += score;
      return {
        index: idx + 1,
        driftScore: score,
        driftAvg: rollingSum / (idx + 1),
        severity: event.severity,
        timestamp: event.timestamp,
      };
    });
  }, [driftEvents]);

  const driftSeverityData = useMemo(() => {
    const counts = driftSummary?.severity_counts || { LOW: 0, MEDIUM: 0, HIGH: 0 };
    return [
      { label: 'LOW', count: counts.LOW, fill: 'var(--color-driftLow)' },
      { label: 'MEDIUM', count: counts.MEDIUM, fill: 'var(--color-driftMedium)' },
      { label: 'HIGH', count: counts.HIGH, fill: 'var(--color-driftHigh)' },
    ];
  }, [driftSummary]);

  const driftScatterData = useMemo(() => {
    if (!driftEvents.length) {
      return [];
    }
    return driftEvents
      .filter((event) => event.projection_x !== null && event.projection_x !== undefined)
      .filter((event) => event.projection_y !== null && event.projection_y !== undefined)
      .map((event) => ({
        x: event.projection_x as number,
        y: event.projection_y as number,
        severity: event.severity,
        score: event.score,
      }));
  }, [driftEvents]);

  const driftScatterTsneData = useMemo(() => {
    return driftScatterData;
  }, [driftScatterData]);

  const driftModelComparison = useMemo(() => {
    if (!driftEvents.length) {
      return [];
    }
    const modelMap = new Map<string, { count: number; avgScore: number; high: number; medium: number; low: number }>();
    driftEvents.forEach((event) => {
      const key = event.model_name || event.model_type || 'Unknown';
      const entry = modelMap.get(key) || { count: 0, avgScore: 0, high: 0, medium: 0, low: 0 };
      entry.count += 1;
      entry.avgScore += event.score || 0;
      if (event.severity === 'HIGH') {
        entry.high += 1;
      } else if (event.severity === 'MEDIUM') {
        entry.medium += 1;
      } else {
        entry.low += 1;
      }
      modelMap.set(key, entry);
    });
    return Array.from(modelMap.entries()).map(([model, entry]) => ({
      model,
      count: entry.count,
      avgScore: entry.count ? entry.avgScore / entry.count : 0,
      high: entry.high,
      medium: entry.medium,
      low: entry.low,
    }));
  }, [driftEvents]);

  const handleTrainingLogScroll = () => {
    const logEl = trainingLogRef.current;
    if (!logEl) {
      return;
    }
    const threshold = 24;
    const atBottom = logEl.scrollHeight - logEl.scrollTop - logEl.clientHeight < threshold;
    setIsLogPinned(atBottom);
  };

  useEffect(() => {
    const logEl = trainingLogRef.current;
    if (!logEl || !isLogPinned) {
      return;
    }
    logEl.scrollTop = logEl.scrollHeight;
  }, [activeTrainingJob?.logs, isLogPinned]);

  const confusionMatrix = trainingMetrics?.confusion_matrix || [];
  const confusionLabels = trainingMetrics?.class_names || [];
  const confusionMax = useMemo(() => {
    if (!confusionMatrix.length) {
      return 0;
    }
    return confusionMatrix.flat().reduce((max, value) => Math.max(max, value), 0);
  }, [confusionMatrix]);

  const getConfusionColor = (value: number, isDiagonal: boolean) => {
    const max = confusionMax || 1;
    const intensity = Math.min(value / max, 1);
    const hue = isDiagonal ? 150 : 25;
    const saturation = isDiagonal ? 70 : 80;
    const lightness = isDiagonal ? 40 : 55;
    const alpha = 0.15 + intensity * 0.75;
    return `hsl(${hue} ${saturation}% ${lightness}% / ${alpha})`;
  };

  const MetricLineChart = ({
    lines,
    yLabel,
    yDomain,
    yTickFormatter,
  }: {
    lines: LineSeries[];
    yLabel: string;
    yDomain?: [number, number] | ['auto', 'auto'];
    yTickFormatter?: (value: number) => string;
  }) => (
    <ChartContainer config={chartConfig} className="h-56 w-full">
      <LineChart data={chartData} margin={{ top: 8, right: 12, bottom: 24, left: 12 }}>
        <CartesianGrid vertical={false} strokeDasharray="3 3" />
        <XAxis
          dataKey="epoch"
          tickLine={false}
          axisLine={false}
          dy={6}
          label={{ value: 'Epoch', position: 'bottom', offset: 6 }}
        />
        <YAxis
          tickLine={false}
          axisLine={false}
          domain={yDomain}
          tickFormatter={yTickFormatter}
          label={{ value: yLabel, angle: -90, position: 'insideLeft' }}
        />
        <ChartTooltip
          cursor={false}
          content={<ChartTooltipContent />}
          labelFormatter={(value) => `Epoch ${value}`}
        />
        <Legend verticalAlign="top" height={24} iconType="circle" itemSorter={null} />
        {lines.map((line) => (
          <Line
            key={line.key}
            type="monotone"
            dataKey={line.key}
            name={line.name || chartConfig[line.key as keyof typeof chartConfig]?.label}
            stroke={`var(--color-${line.key})`}
            strokeWidth={2.5}
            dot={{ r: 3, strokeWidth: 1, fill: `var(--color-${line.key})` }}
            activeDot={{ r: 5 }}
            connectNulls
            isAnimationActive={false}
          />
        ))}
      </LineChart>
    </ChartContainer>
  );

  const DriftScatterTooltip = ({ active, payload }: { active?: boolean; payload?: Array<{ payload: any }> }) => {
    if (!active || !payload || !payload.length) {
      return null;
    }
    const point = payload[0].payload as { x: number; y: number; severity: string; score: number };
    return (
      <div className="rounded-lg border border-border bg-background px-3 py-2 text-xs font-mono text-muted-foreground shadow-lg">
        <div className="text-foreground">Severity: {point.severity}</div>
        <div>Score: {point.score.toFixed(3)}</div>
        <div>X: {point.x.toFixed(2)}</div>
        <div>Y: {point.y.toFixed(2)}</div>
      </div>
    );
  };

  const userInitial = (username || 'U').trim().slice(0, 1).toUpperCase();

  return (
    <div className="min-h-screen flex flex-col lg:flex-row bg-background">
      {activeError && (
        <div
          role="alert"
          aria-live="assertive"
          className="fixed right-4 top-4 z-[70] flex max-w-md items-start gap-3 rounded-lg border border-destructive/30 bg-destructive/10 p-4 text-destructive shadow-lg backdrop-blur"
        >
          <AlertCircle className="mt-0.5 h-5 w-5 shrink-0" />
          <div className="min-w-0 flex-1">
            <p className="font-medium text-foreground">Error</p>
            <p className="mt-1 text-sm">{activeError}</p>
          </div>
          <button
            type="button"
            onClick={() => setActiveError('')}
            className="rounded p-1 text-destructive/70 transition-colors hover:bg-destructive/10 hover:text-destructive"
            aria-label="Dismiss error"
          >
            <X className="h-4 w-4" />
          </button>
        </div>
      )}

      {/* Mobile Header */}
      <div className="lg:hidden sticky top-0 z-40 flex items-center justify-between border-b border-border bg-card/80 px-5 py-3.5 backdrop-blur-xl">
        <Wordmark size="sm" />
        <div className="flex items-center gap-1.5">
          <ThemeToggle />
          <button
            onClick={() => setIsMobileMenuOpen(!isMobileMenuOpen)}
            className="rounded-lg p-2 text-foreground hover:bg-muted"
            aria-label="Toggle menu"
          >
            {isMobileMenuOpen ? <X className="w-5 h-5" /> : <Menu className="w-5 h-5" />}
          </button>
        </div>
      </div>

      {/* Mobile Menu */}
      {isMobileMenuOpen && (
        <div className="lg:hidden fixed inset-0 z-50 bg-background px-5 pt-20">
          <span className="eyebrow text-muted-foreground/60">Console</span>
          <div className="mt-4 space-y-1">
            {navItems.map((item) => {
              const active = activeSection === item.id;
              return (
                <button
                  key={item.id}
                  onClick={() => {
                    setActiveSection(item.id as typeof activeSection);
                    setIsMobileMenuOpen(false);
                  }}
                  className={`group flex w-full items-center gap-3 rounded-lg px-3 py-3 text-left transition-colors ${
                    active
                      ? 'bg-secondary text-foreground'
                      : 'text-muted-foreground hover:bg-secondary/60 hover:text-foreground'
                  }`}
                >
                  <item.icon className="h-[18px] w-[18px]" strokeWidth={1.75} />
                  <span className="text-sm font-medium">{item.label}</span>
                </button>
              );
            })}
          </div>
          <div className="mt-4 space-y-1 border-t border-border pt-4">
            <button
              onClick={() => {
                onNavigateToSettings();
                setIsMobileMenuOpen(false);
              }}
              className="flex w-full items-center gap-3 rounded-lg px-3 py-3 text-left text-muted-foreground transition-colors hover:bg-secondary/60 hover:text-foreground"
            >
              <SettingsIcon className="h-[18px] w-[18px]" strokeWidth={1.75} />
              <span className="text-sm font-medium">Settings</span>
            </button>
            <button
              onClick={onLogout}
              className="flex w-full items-center gap-3 rounded-lg px-3 py-3 text-left text-muted-foreground transition-colors hover:bg-destructive/10 hover:text-destructive"
            >
              <LogOut className="h-[18px] w-[18px]" strokeWidth={1.75} />
              <span className="text-sm font-medium">Sign out</span>
            </button>
          </div>
        </div>
      )}

      {/* Sidebar - Desktop */}
      <aside className="hidden shrink-0 border-r border-sidebar-border bg-sidebar lg:flex lg:w-64 lg:flex-col">
        <div className="flex h-16 items-center border-b border-sidebar-border px-6">
          <Wordmark size="md" />
        </div>

        <nav className="flex-1 px-4 py-6">
          <span className="eyebrow px-3 text-muted-foreground/50">Console</span>
          <div className="mt-3 space-y-1">
            {navItems.map((item) => {
              const active = activeSection === item.id;
              return (
                <button
                  key={item.id}
                  onClick={() => setActiveSection(item.id as typeof activeSection)}
                  className={`group relative flex w-full items-center gap-3 rounded-lg px-3 py-2.5 text-left transition-colors ${
                    active
                      ? 'bg-sidebar-accent text-foreground'
                      : 'text-muted-foreground hover:bg-sidebar-accent/50 hover:text-foreground'
                  }`}
                >
                  {active && (
                    <span className="absolute left-0 top-1/2 h-5 w-[3px] -translate-y-1/2 rounded-full bg-accent" />
                  )}
                  <item.icon className="h-[18px] w-[18px]" strokeWidth={1.75} />
                  <span className="text-sm font-medium">{item.label}</span>
                </button>
              );
            })}
          </div>
        </nav>

        <div className="space-y-3 border-t border-sidebar-border p-4">
          <div className="flex items-center gap-3 px-2">
            <span className="flex h-9 w-9 shrink-0 items-center justify-center rounded-full bg-accent font-display text-sm font-semibold text-accent-foreground">
              {userInitial}
            </span>
            <div className="min-w-0 flex-1">
              <p className="truncate text-sm font-medium text-foreground">{username}</p>
              <p className="eyebrow mt-0.5 text-muted-foreground/50">Operator</p>
            </div>
          </div>
          <div className="flex items-center gap-1">
            <button
              onClick={onNavigateToSettings}
              className="flex flex-1 items-center justify-center gap-2 rounded-lg px-3 py-2 text-sm font-medium text-muted-foreground transition-colors hover:bg-sidebar-accent hover:text-foreground"
            >
              <SettingsIcon className="h-4 w-4" /> Settings
            </button>
            <ThemeToggle />
            <button
              onClick={onLogout}
              aria-label="Sign out"
              className="rounded-lg p-2 text-muted-foreground transition-colors hover:bg-destructive/10 hover:text-destructive"
            >
              <LogOut className="h-4 w-4" />
            </button>
          </div>
        </div>
      </aside>

      {/* Main Content */}
      <div className="flex-1 flex flex-col lg:flex-row overflow-hidden">
        {/* Input Panel */}
        {activeSection === 'inference' && (
          <div className={`input-panel shrink-0 bg-card border-b lg:border-b-0 lg:border-r border-border transition-all duration-300 ${isInputPanelOpen ? 'lg:w-96' : 'lg:w-14'} overflow-hidden`}>
            {/* Collapsed rail (desktop only) — always offers a way to reopen */}
            <div className={`${isInputPanelOpen ? 'hidden' : 'hidden lg:flex'} flex-col items-center gap-4 pt-5`}>
              <button
                onClick={() => setIsInputPanelOpen(true)}
                aria-label="Open inference input"
                title="Open inference input"
                className="rounded-lg p-2 text-muted-foreground transition-colors hover:bg-muted hover:text-foreground"
              >
                <PanelLeftOpen className="h-5 w-5" />
              </button>
              <span className="eyebrow rotate-180 text-muted-foreground/60 [writing-mode:vertical-rl]">
                Inference Input
              </span>
            </div>

            <div className={`p-6 space-y-6 ${isInputPanelOpen ? '' : 'lg:hidden'}`}>
              <div className="flex items-center justify-between">
                <h2 className="text-foreground">Inference Input</h2>
                <button
                  onClick={() => setIsInputPanelOpen(false)}
                  aria-label="Collapse panel"
                  title="Collapse panel"
                  className="hidden rounded p-1 text-muted-foreground transition-colors hover:bg-muted hover:text-foreground lg:block"
                >
                  <PanelLeftClose className="h-5 w-5" />
                </button>
              </div>

              <p className="font-mono text-muted-foreground">Signed in as {username}</p>

              <form action="/analyze" method="post" encType="multipart/form-data" onSubmit={handleAnalyze} className="space-y-6">
                {/* File Upload */}
                <div>
                  <label className="block mb-2 text-foreground">Upload Image</label>
                  <div
                    onClick={() => fileInputRef.current?.click()}
                    className="border-2 border-dashed border-border rounded-lg p-6 text-center cursor-pointer hover:border-accent transition-colors bg-input-background"
                  >
                    <Upload className="w-8 h-8 mx-auto mb-2 text-muted-foreground" />
                    <p className="text-muted-foreground mb-1">Click to upload</p>
                    <p className="font-mono text-muted-foreground">.jpg, .jpeg, .png</p>
                    {selectedFile && (
                      <p
                        id="filePreviewName"
                        className="mt-2 text-foreground font-mono truncate"
                        title={selectedFile.name}
                      >
                        {selectedFile.name}
                      </p>
                    )}
                  </div>
                  <input
                    ref={fileInputRef}
                    type="file"
                    id="fileInput"
                    name="image"
                    onChange={handleFileChange}
                    accept=".jpg,.jpeg,.png"
                    className="hidden"
                  />
                </div>

                {/* Sample Selection */}
                <div>
                  <label className="block mb-2 text-foreground">Or Select Sample</label>
                  <div className="space-y-2">
                    {samples.map((sample) => (
                      <label
                        key={sample.value}
                        className="flex items-center gap-3 p-3 border border-border rounded-lg cursor-pointer hover:bg-muted transition-colors"
                      >
                        <input
                          type="radio"
                          name="sample_image"
                          value={sample.value}
                          checked={selectedSample === sample.value}
                          onChange={() => handleSampleSelect(sample.value)}
                          className="w-4 h-4 text-accent focus:ring-accent"
                        />
                        {sample.url ? (
                          <img src={sample.url} alt={sample.label} className="w-8 h-8 rounded object-cover" />
                        ) : (
                          <ImageIcon className="w-4 h-4 text-muted-foreground" />
                        )}
                        <span className="flex-1 font-mono truncate" title={sample.label}>
                          {sample.label}
                        </span>
                      </label>
                    ))}
                  </div>
                </div>

                {/* Selected image preview */}
                {previewUrl && (
                  <div>
                    <div className="mb-2 flex items-center justify-between">
                      <label className="text-foreground">Preview</label>
                      <button
                        type="button"
                        onClick={clearImageSelection}
                        className="inline-flex items-center gap-1 text-xs text-muted-foreground transition-colors hover:text-destructive"
                      >
                        <X className="h-3.5 w-3.5" />
                        Clear
                      </button>
                    </div>
                    <div className="overflow-hidden rounded-lg border border-border bg-input-background">
                      <div className="flex items-center justify-center bg-[length:16px_16px] bg-[linear-gradient(45deg,var(--muted)_25%,transparent_25%),linear-gradient(-45deg,var(--muted)_25%,transparent_25%),linear-gradient(45deg,transparent_75%,var(--muted)_75%),linear-gradient(-45deg,transparent_75%,var(--muted)_75%)] [background-position:0_0,0_8px,8px_-8px,-8px_0]">
                        <img
                          src={previewUrl}
                          alt={previewName ?? 'Selected image'}
                          className="max-h-56 w-full object-contain"
                        />
                      </div>
                      <div className="flex items-center justify-between gap-2 border-t border-border px-3 py-2">
                        <span className="truncate font-mono text-xs text-foreground" title={previewName ?? ''}>
                          {previewName}
                        </span>
                        {previewKind && (
                          <span className="eyebrow shrink-0 text-muted-foreground/60">{previewKind}</span>
                        )}
                      </div>
                    </div>
                  </div>
                )}

                {/* Optional Model Upload */}
                <div>
                  <label className="block mb-2 text-foreground">Optional Model Checkpoint</label>
                  <div
                    onClick={() => modelInputRef.current?.click()}
                    className="border-2 border-dashed border-border rounded-lg p-4 text-center cursor-pointer hover:border-accent transition-colors bg-input-background"
                  >
                    <Upload className="w-6 h-6 mx-auto mb-2 text-muted-foreground" />
                    <p className="text-muted-foreground mb-1">Upload .pt file</p>
                    <p className="font-mono text-muted-foreground">Max {maxModelUploadMb} MB</p>
                    {selectedModelFile && (
                      <p className="mt-2 text-foreground font-mono truncate" title={selectedModelFile.name}>
                        {selectedModelFile.name}
                      </p>
                    )}
                  </div>
                  <input
                    ref={modelInputRef}
                    type="file"
                    id="modelInput"
                    name="model"
                    onChange={handleModelChange}
                    accept=".pt,.pth"
                    className="hidden"
                  />
                </div>

                <button
                  id="openInputPanel"
                  type="submit"
                  disabled={isAnalyzing || (!selectedFile && !selectedSample)}
                  className="w-full bg-accent hover:bg-accent-600 disabled:bg-muted disabled:text-muted-foreground text-accent-foreground py-3 rounded-lg transition-colors"
                >
                  {isAnalyzing ? 'Analyzing...' : 'Run Analysis'}
                </button>
              </form>
            </div>
          </div>
        )}

        {/* Main Content Area */}
        <div className="flex-1 overflow-auto px-6 py-8 lg:px-10 lg:py-10 space-y-8">
          {activeSection === 'dashboard' && (
            <DashboardOverview username={username} refreshToken={dashboardRefreshToken} />
          )}

          {activeSection === 'inference' && (
            <>
              {message && (
                <div
                  ref={inferenceErrorRef}
                  tabIndex={messageType === 'error' ? -1 : undefined}
                  role={messageType === 'error' ? 'alert' : 'status'}
                  aria-live={messageType === 'error' ? 'assertive' : 'polite'}
                  className={`rounded-lg border px-4 py-3 outline-none focus:ring-2 focus:ring-ring ${messageType === 'error' ? 'border-destructive/30 bg-destructive/10 text-destructive' : 'border-success/30 bg-success/10 text-success'}`}
                >
                  {message}
                </div>
              )}

              <div className="grid grid-cols-1 xl:grid-cols-3 gap-6">
                <div className="xl:col-span-2 space-y-6">
                  <div className="pipeline-panel bg-card rounded-lg border border-border p-6">
                    <div className="flex items-center justify-between mb-4">
                      <h2 className="text-foreground">Analysis Pipeline</h2>
                      <div className="flex items-center gap-2 text-muted-foreground">
                        <Activity className="w-4 h-4" />
                        <span className="font-mono">{pipelineStages.filter((stage) => stage.status !== 'pending').length}/9 stages</span>
                      </div>
                    </div>
                    <div className="space-y-3">
                      {pipelineStages.map((stage) => (
                        <div key={stage.id} className="border border-border rounded-lg overflow-hidden">
                          <div
                            onClick={() => setExpandedStage(expandedStage === stage.id ? null : stage.id)}
                            className="flex items-center justify-between p-4 cursor-pointer hover:bg-muted/50 transition-colors"
                          >
                            <div className="flex items-center gap-3 flex-1">
                              {getStatusIcon(stage.status)}
                              <div className="flex-1">
                                <div className="flex items-center justify-between mb-1">
                                  <span className="font-mono text-foreground">{stage.name}</span>
                                  {stage.duration && (
                                    <span className="font-mono text-muted-foreground ml-2">{stage.duration}</span>
                                  )}
                                </div>
                                {stage.status === 'running' && stage.progress !== undefined && (
                                  <div className="w-full bg-muted rounded-full h-1.5 mt-2">
                                    <div
                                      className="bg-accent h-1.5 rounded-full transition-all duration-300"
                                      style={{ width: `${stage.progress}%` }}
                                    />
                                  </div>
                                )}
                              </div>
                            </div>
                            {expandedStage === stage.id ? <ChevronUp className="w-4 h-4 ml-2" /> : <ChevronDown className="w-4 h-4 ml-2" />}
                          </div>
                          {expandedStage === stage.id && stage.message && (
                            <div className="px-4 pb-4 pt-2 border-t border-border bg-muted/30">
                              <p className="font-mono text-muted-foreground break-words">
                                {stage.message}
                              </p>
                            </div>
                          )}
                        </div>
                      ))}
                    </div>
                  </div>

                  <div className="verdict-card bg-card rounded-lg border border-border p-6">
                    <h2 className="mb-4 text-foreground">Current Analysis</h2>
                    {backendResult ? (
                      <div className="p-6 bg-muted/40 border border-border rounded-lg space-y-3">
                        <h3 className="text-foreground mb-1">{backendResult.decision_reason}</h3>
                        <p className="font-mono text-muted-foreground truncate" title={backendResult.status.replaceAll('_', ' ')}>
                          Status: {backendResult.status.replaceAll('_', ' ')}
                        </p>
                        <div className="grid grid-cols-2 gap-3 font-mono">
                          <div className="flex items-center gap-2 min-w-0">
                            <Database className="w-4 h-4 text-muted-foreground" />
                            <span className="text-muted-foreground truncate" title={backendResult.prediction || 'N/A'}>
                              Prediction: {backendResult.prediction || 'N/A'}
                            </span>
                          </div>
                          <div className="flex items-center gap-2 min-w-0">
                            <Lock className="w-4 h-4 text-muted-foreground" />
                            <span
                              className="text-muted-foreground truncate"
                              title={backendResult.confidence ? `${(backendResult.confidence * 100).toFixed(2)}%` : 'N/A'}
                            >
                              Confidence: {backendResult.confidence ? `${(backendResult.confidence * 100).toFixed(2)}%` : 'N/A'}
                            </span>
                          </div>
                          <div className="flex items-center gap-2 min-w-0">
                            <Shield className="w-4 h-4 text-muted-foreground" />
                            <span className="text-muted-foreground truncate" title={backendResult.model_name || 'EfficientNet-B0'}>
                              Model: {backendResult.model_name || 'EfficientNet-B0'}
                            </span>
                          </div>
                          <div className="flex items-center gap-2 min-w-0">
                            <Activity className="w-4 h-4 text-muted-foreground" />
                            <span className="text-muted-foreground truncate" title={backendResult.risk_level}>
                              Risk: {backendResult.risk_level}
                            </span>
                          </div>
                        </div>
                      </div>
                    ) : (
                      <div className="p-6 bg-warning/10 border border-warning/20 rounded-lg">
                        <div className="flex items-start gap-4">
                          <div className="p-3 bg-warning/20 rounded-lg">
                            <Zap className="w-6 h-6 text-warning" />
                          </div>
                          <div className="flex-1">
                            <h3 className="text-foreground mb-1">Pipeline Ready</h3>
                            <p className="font-mono text-muted-foreground mb-3">Run analysis to inspect your 9-stage security pipeline output.</p>
                          </div>
                        </div>
                      </div>
                    )}
                  </div>
                </div>

                <div className="space-y-6">
                  <div className="bg-card rounded-lg border border-border p-6">
                    <h2 className="mb-4 text-foreground">Inference Model Information</h2>
                    {backendResult ? (
                      <div className="space-y-2 font-mono text-muted-foreground">
                        <div>Source: {(backendResult.model_source || 'default').toUpperCase()}</div>
                        <div>Architecture: {backendResult.model_type || 'EfficientNet-B0'}</div>
                        <div>Checkpoint: {backendResult.model_name || 'EfficientNet-B0'}</div>
                        <div>Status: {backendResult.checkpoint_loaded ? 'Loaded Successfully' : 'Unavailable'}</div>
                        <div>Classes: {classLabelSummary}</div>
                        <div>Num Classes: {backendResult.num_classes ?? 1000}</div>
                        <div>Created At: {backendResult.model_created_at || 'N/A'}</div>
                        <div>Reconstruction: {backendResult.reconstruction_status || 'default_loaded'}</div>
                      </div>
                    ) : (
                      <p className="font-mono text-muted-foreground">No inference data available yet.</p>
                    )}
                  </div>
                  <div className="bg-card rounded-lg border border-border p-6">
                    <h2 className="mb-4 text-foreground">Drift Analysis</h2>
                    {backendResult ? (
                      <div className="space-y-2 font-mono text-muted-foreground">
                        <div className="flex items-center justify-between gap-3">
                          <span>Severity: {backendResult.drift_severity || 'UNAVAILABLE'}</span>
                          <span className={`px-2 py-1 rounded text-xs font-mono ${
                            backendResult.drift_severity === 'HIGH'
                              ? 'bg-destructive/20 text-destructive'
                              : backendResult.drift_severity === 'MEDIUM'
                                ? 'bg-warning/20 text-warning'
                                : 'bg-success/20 text-success'
                          }`}>
                            {backendResult.drift_severity || 'UNAVAILABLE'}
                          </span>
                        </div>
                        <div>Score: {backendResult.drift_score ?? 'N/A'}</div>
                        <div>Status: {backendResult.drift_status || 'No drift baseline available'}</div>
                        <div>Distance: {backendResult.drift_distance ?? 'N/A'}</div>
                        <div>Reference: {backendResult.drift_reference || 'N/A'}</div>
                      </div>
                    ) : (
                      <p className="font-mono text-muted-foreground">No drift data available yet.</p>
                    )}
                  </div>
                  <div className="bg-card rounded-lg border border-border p-6">
                    <h2 className="mb-4 text-foreground">Security Signals</h2>
                    {backendResult ? (
                      <div className="space-y-2 font-mono text-muted-foreground">
                        <div>Risk: {backendResult.risk_level}</div>
                        <div>Status: {backendResult.status.replaceAll('_', ' ')}</div>
                        <div>Anomaly: {backendResult.anomaly ? 'Detected' : 'Normal'}</div>
                        <div>
                          Adversarial:{' '}
                          {backendResult.adversarial
                            ? 'Detected'
                            : backendResult.adversarial_available === false
                              ? 'Not checked'
                              : 'Normal'}
                        </div>
                        <div className="rounded-md border border-border/60 bg-background/30 p-2 text-xs">
                          Runtime Poison Suspicion:{' '}
                          {backendResult.runtime_poison_suspicion
                            ? 'Elevated'
                            : backendResult.runtime_poison_available === false
                              ? 'Unavailable'
                              : 'Normal'}
                          {backendResult.runtime_poison_probability !== null &&
                            backendResult.runtime_poison_probability !== undefined && (
                              <span> · {Math.round(backendResult.runtime_poison_probability * 100)}%</span>
                            )}
                        </div>
                      </div>
                    ) : (
                      <p className="font-mono text-muted-foreground">Signals will appear after an inference run.</p>
                    )}
                  </div>
                </div>
              </div>

              <div className="audit-list bg-card rounded-lg border border-border p-6">
                <h2 className="mb-4 text-foreground">Audit Log</h2>
                {auditLog.length ? (
                  <div className="space-y-2">
                    {auditLog.map((entry) => (
                      <div key={entry.id} className="p-3 border border-border rounded-lg hover:bg-muted/50 transition-colors">
                        <div className="flex items-start gap-3">
                          <span className={`px-2 py-1 rounded font-mono ${getAuditStatusColor(entry.status)}`}>
                            {entry.status.toUpperCase()}
                          </span>
                          <div className="flex-1">
                            <div className="flex items-start justify-between">
                              <span className="text-foreground">{entry.action}</span>
                              <span className="font-mono text-muted-foreground">{entry.timestamp}</span>
                            </div>
                            {entry.details && (
                              <p className="font-mono text-muted-foreground mt-1">{entry.details}</p>
                            )}
                          </div>
                        </div>
                      </div>
                    ))}
                  </div>
                ) : (
                  <p className="font-mono text-muted-foreground">No audit entries yet.</p>
                )}
              </div>
            </>
          )}

          {activeSection === 'training' && (
            <>
              {(trainingError || trainingMessage) && (
                <div
                  ref={trainingErrorRef}
                  tabIndex={trainingError ? -1 : undefined}
                  role={trainingError ? 'alert' : 'status'}
                  aria-live={trainingError ? 'assertive' : 'polite'}
                  className={`rounded-lg border px-4 py-3 outline-none focus:ring-2 focus:ring-ring ${trainingError ? 'border-destructive/30 bg-destructive/10 text-destructive' : 'border-success/30 bg-success/10 text-success'}`}
                >
                  {trainingError || trainingMessage}
                </div>
              )}

              <div className="flex items-center justify-between">
                <h2 className="text-foreground">Training Workspace</h2>
                <button
                  onClick={() => void loadTrainingOverview()}
                  className="flex items-center gap-2 px-3 py-2 border border-border rounded-lg hover:bg-muted transition-colors"
                >
                  <RefreshCw className="w-4 h-4" />
                  <span className="font-mono text-sm">Refresh</span>
                </button>
              </div>

              <div className="bg-card rounded-lg border border-border p-6 space-y-4">
                <div className="flex items-center gap-3">
                  <Upload className="w-5 h-5 text-accent" />
                  <h3 className="text-foreground">Dataset Upload</h3>
                </div>
                <form onSubmit={handleDatasetUpload} className="space-y-4">
                    <div
                      onClick={() => datasetInputRef.current?.click()}
                      className="border-2 border-dashed border-border rounded-lg p-4 text-center cursor-pointer hover:border-accent transition-colors bg-input-background"
                    >
                      <p className="text-muted-foreground mb-1">Upload dataset.zip</p>
                      <p className="font-mono text-muted-foreground">Max {maxDatasetUploadMb} MB</p>
                      {datasetFile && <p className="mt-2 font-mono text-foreground">{datasetFile.name}</p>}
                    </div>
                    <input
                      ref={datasetInputRef}
                      type="file"
                      accept=".zip"
                      className="hidden"
                      onChange={(event) => setDatasetFile(event.target.files?.[0] || null)}
                    />
                    <p className="font-mono text-muted-foreground">
                      Expected structure: dataset/ &gt; class folders and classes.json.
                    </p>
                    <button
                      type="submit"
                      disabled={isDatasetUploading}
                      className="w-full bg-accent hover:bg-accent-600 disabled:bg-muted disabled:text-muted-foreground text-accent-foreground py-2.5 rounded-lg transition-colors"
                    >
                      {isDatasetUploading ? 'Uploading & Scanning...' : 'Upload, Validate & Scan'}
                    </button>
                </form>
                <div className="pt-2">
                    <h4 className="font-mono text-sm text-muted-foreground mb-2">Validated Datasets</h4>
                    {datasets.length ? (
                      <div className="space-y-2">
                        {datasets.slice(0, 4).map((dataset) => (
                          <div key={dataset.dataset_id} className="border border-border rounded-lg p-3">
                            <div className="text-foreground font-mono text-sm">{dataset.source_name || dataset.dataset_id}</div>
                            <div className="text-muted-foreground font-mono text-xs">{dataset.image_count} images · {dataset.class_names.join(', ')}</div>
                            {dataset.poisoning_scan && (
                              <div className="mt-1 font-mono text-xs text-accent">
                                Risk: {dataset.poisoning_scan.dataset_risk_level || 'N/A'} · Flagged: {dataset.poisoning_scan.suspicious_count ?? 0}
                              </div>
                            )}
                          </div>
                        ))}
                      </div>
                    ) : (
                      <p className="font-mono text-muted-foreground">No datasets uploaded yet.</p>
                    )}
                  </div>
                </div>

              <div className="grid grid-cols-1 xl:grid-cols-2 gap-6">
                <DatasetSecurityReportCard
                  report={activeSecurityReport}
                  isLoading={isDatasetUploading}
                />
                <FlaggedSamplesGrid
                  samples={activeSecurityReport?.flagged_samples || []}
                  isLoading={isDatasetUploading}
                />
              </div>

              {activeSecurityReport && !isDatasetUploading && (
                <LabelSuspects report={activeSecurityReport} />
              )}

              <div className="bg-card rounded-lg border border-border p-6 space-y-4">
                <div className="flex items-center gap-3">
                  <PlayCircle className="w-5 h-5 text-accent" />
                  <h3 className="text-foreground">Training Configuration</h3>
                </div>
                <form onSubmit={handleTrainingStart} className="space-y-4">
                    <div>
                      <label className="block mb-2 text-foreground">Dataset</label>
                      <select
                        value={selectedDatasetId}
                        onChange={(event) => setSelectedDatasetId(event.target.value)}
                        className="w-full px-4 py-2.5 bg-input-background border border-input rounded-lg focus:outline-none focus:ring-2 focus:ring-ring text-foreground"
                      >
                        <option value="">Select dataset</option>
                        {datasets.map((dataset) => (
                          <option key={dataset.dataset_id} value={dataset.dataset_id}>
                            {dataset.source_name || dataset.dataset_id}
                          </option>
                        ))}
                      </select>
                    </div>
                    <div>
                      <label className="block mb-2 text-foreground">Model</label>
                      <select
                        value={trainingConfig.model_type}
                        onChange={(event) => setTrainingConfig((prev) => ({ ...prev, model_type: event.target.value }))}
                        className="w-full px-4 py-2.5 bg-input-background border border-input rounded-lg focus:outline-none focus:ring-2 focus:ring-ring text-foreground"
                      >
                        {supportedModels.map((model) => (
                          <option key={model.id} value={model.id}>
                            {model.label}
                          </option>
                        ))}
                      </select>
                    </div>
                    <div className="grid grid-cols-2 gap-4">
                      <div>
                        <label className="block mb-2 text-foreground">Epochs</label>
                        <input
                          type="number"
                          min={1}
                          max={50}
                          value={trainingConfig.epochs}
                          onChange={(event) => setTrainingConfig((prev) => ({ ...prev, epochs: Number(event.target.value) }))}
                          className="w-full px-4 py-2.5 bg-input-background border border-input rounded-lg focus:outline-none focus:ring-2 focus:ring-ring text-foreground"
                        />
                      </div>
                      <div>
                        <label className="block mb-2 text-foreground">Batch Size</label>
                        <input
                          type="number"
                          min={1}
                          max={256}
                          value={trainingConfig.batch_size}
                          onChange={(event) => setTrainingConfig((prev) => ({ ...prev, batch_size: Number(event.target.value) }))}
                          className="w-full px-4 py-2.5 bg-input-background border border-input rounded-lg focus:outline-none focus:ring-2 focus:ring-ring text-foreground"
                        />
                      </div>
                    </div>
                    <div>
                      <label className="block mb-2 text-foreground">Learning Rate</label>
                      <input
                        type="number"
                        step="0.000001"
                        min={0}
                        max={0.1}
                        value={trainingConfig.learning_rate}
                        onChange={(event) => setTrainingConfig((prev) => ({ ...prev, learning_rate: Number(event.target.value) }))}
                        className="w-full px-4 py-2.5 bg-input-background border border-input rounded-lg focus:outline-none focus:ring-2 focus:ring-ring text-foreground"
                      />
                    </div>
                    <label className="flex items-center justify-between p-3 border border-border rounded-lg cursor-pointer hover:bg-muted transition-colors">
                      <span className="font-mono text-muted-foreground">Freeze backbone</span>
                      <input
                        type="checkbox"
                        checked={trainingConfig.freeze_backbone}
                        onChange={(event) => setTrainingConfig((prev) => ({ ...prev, freeze_backbone: event.target.checked }))}
                        className="w-5 h-5 rounded border-border text-accent focus:ring-accent"
                      />
                    </label>
                    {requiresSecurityOverride && (
                      <label className="flex items-start gap-3 p-3 border border-warning/30 rounded-lg bg-warning/10 cursor-pointer">
                        <input
                          type="checkbox"
                          checked={securityOverride}
                          onChange={(event) => setSecurityOverride(event.target.checked)}
                          className="mt-1 w-5 h-5 rounded border-border text-accent focus:ring-accent"
                        />
                        <span className="font-mono text-sm text-foreground">
                          Manual security override required. Dataset poisoning risk is HIGH.
                        </span>
                      </label>
                    )}
                    <button
                      type="submit"
                      disabled={isTrainingStarting}
                      className="w-full bg-accent hover:bg-accent-600 disabled:bg-muted disabled:text-muted-foreground text-accent-foreground py-2.5 rounded-lg transition-colors"
                    >
                      {isTrainingStarting ? 'Starting...' : 'Start Training'}
                    </button>
                  </form>
              </div>

              <div className="grid grid-cols-1 xl:grid-cols-2 gap-6">
                <div className="bg-card rounded-lg border border-border p-6 space-y-4">
                  <div className="flex items-center gap-3">
                    <Activity className="w-5 h-5 text-accent" />
                    <h3 className="text-foreground">Training Progress</h3>
                  </div>
                  {activeTrainingJob ? (
                    <>
                      <div className="flex items-center justify-between font-mono text-muted-foreground">
                        <span>Status: {activeTrainingJob.status}</span>
                        <span>{activeTrainingJob.current_epoch || 0}/{activeTrainingJob.epochs || 0} epochs</span>
                      </div>
                      <div className="w-full bg-muted rounded-full h-2">
                        <div
                          className="bg-accent h-2 rounded-full transition-all"
                          style={{ width: `${activeTrainingJob.progress || 0}%` }}
                        />
                      </div>
                      <div className="font-mono text-muted-foreground break-all">
                        Job ID: {activeTrainingJob.job_id}
                      </div>
                      <div className="grid grid-cols-2 gap-3 font-mono text-muted-foreground">
                        <div>Train Acc: {(trainingMetrics?.final_train_accuracy ?? 0).toFixed(3)}</div>
                        <div>Val Acc: {(trainingMetrics?.final_val_accuracy ?? 0).toFixed(3)}</div>
                        <div>Precision: {(trainingMetrics?.final_precision ?? 0).toFixed(3)}</div>
                        <div>Recall: {(trainingMetrics?.final_recall ?? 0).toFixed(3)}</div>
                        <div>F1: {(trainingMetrics?.final_f1 ?? 0).toFixed(3)}</div>
                        <div>Total Time: {(trainingMetrics?.total_duration_sec ?? 0).toFixed(1)}s</div>
                      </div>
                      {metricSummary ? (
                        <div className="rounded-lg border border-border/60 bg-muted/30 p-3">
                          <div className="mb-2 text-xs font-mono text-muted-foreground">Training Summary</div>
                          <div className="grid grid-cols-2 gap-2 text-xs font-mono text-muted-foreground">
                            <div>Latest Epoch: {metricSummary.latestEpoch}</div>
                            <div>Best Val Acc: {metricSummary.bestValAcc.toFixed(3)}</div>
                            <div>Latest Train Loss: {metricSummary.latestTrainLoss.toFixed(3)}</div>
                            <div>Latest Val Loss: {metricSummary.latestValLoss.toFixed(3)}</div>
                            <div>Best F1: {metricSummary.bestF1.toFixed(3)}</div>
                            <div>Epoch Time: {metricSummary.latestEpochDuration.toFixed(1)}s</div>
                          </div>
                        </div>
                      ) : null}
                      <div className="rounded-lg border border-border/60 bg-muted/20">
                        <div className="flex items-center justify-between px-3 py-2 text-xs font-mono text-muted-foreground">
                          <span>Live Logs</span>
                          <span>{isLogPinned ? 'Auto-follow' : 'Scroll paused'}</span>
                        </div>
                        <div
                          ref={trainingLogRef}
                          onScroll={handleTrainingLogScroll}
                          className="max-h-44 overflow-y-auto px-3 pb-3 text-xs font-mono text-muted-foreground"
                          style={{ scrollbarWidth: 'thin', scrollbarColor: 'hsl(var(--border)) transparent' }}
                        >
                          {(activeTrainingJob.logs || []).map((log) => (
                            <div key={log.timestamp} className="break-words py-0.5">
                              <span className="text-muted-foreground/70">{log.timestamp}</span>
                              <span className="mx-2 text-muted-foreground/40">•</span>
                              <span className="text-muted-foreground">{log.message}</span>
                            </div>
                          ))}
                        </div>
                      </div>
                    </>
                  ) : (
                    <p className="font-mono text-muted-foreground">No active training jobs.</p>
                  )}
                </div>

                <div className="bg-card rounded-lg border border-border p-6 flex flex-col">
                  <div className="flex items-center gap-3 mb-4">
                    <BarChart3 className="w-5 h-5 text-accent" />
                    <h3 className="text-foreground">Loss (Train vs Val)</h3>
                  </div>
                  {chartData.length ? (
                    <div className="flex-1 flex items-center justify-center">
                      <MetricLineChart
                        yLabel="Loss"
                        yDomain={['auto', 'auto']}
                        yTickFormatter={(value) => value.toFixed(2)}
                        lines={[
                          { key: 'trainLoss' },
                          { key: 'valLoss' },
                        ]}
                      />
                    </div>
                  ) : (
                    <p className="font-mono text-muted-foreground">Metrics will appear once training begins.</p>
                  )}
                </div>
              </div>

              <div className="grid grid-cols-1 xl:grid-cols-2 gap-6">
                <div className="bg-card rounded-lg border border-border p-6">
                  <div className="flex items-center gap-3 mb-4">
                    <BarChart3 className="w-5 h-5 text-accent" />
                    <h3 className="text-foreground">Accuracy (Train vs Val)</h3>
                  </div>
                  {chartData.length ? (
                    <MetricLineChart
                      yLabel="Accuracy"
                      yDomain={[0, 1]}
                      yTickFormatter={(value) => value.toFixed(2)}
                      lines={[
                        { key: 'trainAccuracy' },
                        { key: 'valAccuracy' },
                      ]}
                    />
                  ) : (
                    <p className="font-mono text-muted-foreground">Metrics will appear once training begins.</p>
                  )}
                </div>

                <div className="bg-card rounded-lg border border-border p-6">
                  <div className="flex items-center gap-3 mb-4">
                    <BarChart3 className="w-5 h-5 text-accent" />
                    <h3 className="text-foreground">Precision / Recall / F1</h3>
                  </div>
                  {chartData.length ? (
                    <MetricLineChart
                      yLabel="Score"
                      yDomain={[0, 1]}
                      yTickFormatter={(value) => value.toFixed(2)}
                      lines={[
                        { key: 'precision' },
                        { key: 'recall' },
                        { key: 'f1' },
                      ]}
                    />
                  ) : (
                    <p className="font-mono text-muted-foreground">Metrics will appear once training begins.</p>
                  )}
                </div>
              </div>

              <div className="grid grid-cols-1 xl:grid-cols-2 gap-6">
                <div className="bg-card rounded-lg border border-border p-6">
                  <div className="flex items-center gap-3 mb-4">
                    <BarChart3 className="w-5 h-5 text-accent" />
                    <h3 className="text-foreground">Epoch Duration</h3>
                  </div>
                  {chartData.length ? (
                    <ChartContainer config={chartConfig} className="h-56 w-full">
                      <BarChart data={chartData} margin={{ left: 12, right: 12 }}>
                        <CartesianGrid vertical={false} strokeDasharray="3 3" />
                        <XAxis dataKey="epoch" tickLine={false} axisLine={false} />
                        <YAxis tickLine={false} axisLine={false} tickFormatter={(value) => `${value.toFixed(1)}s`} />
                        <ChartTooltip cursor={false} content={<ChartTooltipContent />} />
                        <Bar dataKey="epochDuration" fill="var(--color-epochDuration)" radius={[4, 4, 0, 0]} />
                      </BarChart>
                    </ChartContainer>
                  ) : (
                    <p className="font-mono text-muted-foreground">Timing metrics will appear once training begins.</p>
                  )}
                </div>

                <div className="bg-card rounded-lg border border-border p-6">
                  <div className="flex items-center gap-3 mb-4">
                    <BarChart3 className="w-5 h-5 text-accent" />
                    <h3 className="text-foreground">Dataset Class Distribution</h3>
                  </div>
                  {classDistributionData.length ? (
                    <ChartContainer config={chartConfig} className="h-56 w-full">
                      <BarChart data={classDistributionData} margin={{ left: 12, right: 12 }}>
                        <CartesianGrid vertical={false} strokeDasharray="3 3" />
                        <XAxis dataKey="label" tickLine={false} axisLine={false} />
                        <YAxis tickLine={false} axisLine={false} />
                        <ChartTooltip cursor={false} content={<ChartTooltipContent />} />
                        <Bar dataKey="count" fill="var(--color-count)" radius={[4, 4, 0, 0]} />
                      </BarChart>
                    </ChartContainer>
                  ) : (
                    <p className="font-mono text-muted-foreground">Upload a dataset to view class distribution.</p>
                  )}
                </div>
              </div>

              <div className="grid grid-cols-1 xl:grid-cols-2 gap-6">
                <div className="bg-card rounded-lg border border-border p-6">
                  <div className="flex items-center gap-3 mb-4">
                    <BarChart3 className="w-5 h-5 text-accent" />
                    <h3 className="text-foreground">Confusion Matrix</h3>
                  </div>
                  {confusionMatrix.length ? (
                    <div className="space-y-3">
                      <p className="text-xs font-mono text-muted-foreground">
                        Higher values appear brighter. Diagonal cells highlight correct classifications.
                      </p>
                      <div className="overflow-auto">
                        <div
                          className="min-w-[520px] grid gap-1 text-xs font-mono text-muted-foreground"
                          style={{
                            gridTemplateColumns: `140px repeat(${confusionMatrix.length}, minmax(48px, 1fr))`,
                          }}
                        >
                          <div className="p-2 text-left text-foreground">True \ Pred</div>
                          {confusionMatrix.map((_, idx) => (
                            <div key={`col-${idx}`} className="p-2 text-center text-foreground">
                              {confusionLabels[idx] || `Class ${idx + 1}`}
                            </div>
                          ))}
                          {confusionMatrix.map((row, rowIdx) => (
                            <Fragment key={`row-${rowIdx}`}>
                              <div className="p-2 text-left text-foreground">
                                {confusionLabels[rowIdx] || `Class ${rowIdx + 1}`}
                              </div>
                              {row.map((value, colIdx) => {
                                const isDiagonal = rowIdx === colIdx;
                                return (
                                  <div
                                    key={`cell-${rowIdx}-${colIdx}`}
                                    className={`rounded-md border border-border/60 p-2 text-center ${
                                      isDiagonal ? 'font-semibold text-foreground' : 'text-muted-foreground'
                                    }`}
                                    style={{ background: getConfusionColor(value, isDiagonal) }}
                                  >
                                    {value}
                                  </div>
                                );
                              })}
                            </Fragment>
                          ))}
                      </div>
                    </div>
                    </div>
                  ) : (
                    <p className="font-mono text-muted-foreground">Confusion matrix will appear after validation epochs.</p>
                  )}
                </div>

                <div className="bg-card rounded-lg border border-border p-6">
                  <div className="flex items-center gap-3 mb-4">
                    <BarChart3 className="w-5 h-5 text-accent" />
                    <h3 className="text-foreground">Per-class Accuracy</h3>
                  </div>
                  {trainingMetrics?.per_class_accuracy && Object.keys(trainingMetrics.per_class_accuracy).length ? (
                    <div className="space-y-2">
                      {Object.entries(trainingMetrics.per_class_accuracy).map(([label, value]) => (
                        <div key={label} className="flex items-center justify-between font-mono text-muted-foreground min-w-0">
                          <span className="truncate" title={label}>{label}</span>
                          <span>{value.toFixed(3)}</span>
                        </div>
                      ))}
                    </div>
                  ) : (
                    <p className="font-mono text-muted-foreground">Per-class accuracy will appear after validation.</p>
                  )}
                </div>
              </div>

              <div className="grid grid-cols-1 xl:grid-cols-2 gap-6">
                <div className="bg-card rounded-lg border border-border p-6">
                  <div className="flex items-center gap-3 mb-4">
                    <History className="w-5 h-5 text-accent" />
                    <h3 className="text-foreground">Training History</h3>
                  </div>
                  {trainingJobs.length ? (
                    <div className="space-y-3">
                      {trainingJobs.slice(0, 5).map((job) => (
                        <div key={job.job_id} className="border border-border rounded-lg p-3">
                          <div className="flex items-center justify-between gap-3 font-mono text-foreground min-w-0">
                            <span className="truncate" title={`Job ID: ${job.job_id}`}>Job ID: {job.job_id}</span>
                            <span className="text-muted-foreground capitalize">{job.status}</span>
                          </div>
                          <div className="font-mono text-xs text-muted-foreground truncate" title={`Dataset: ${job.dataset_id}`}>
                            Epochs: {job.epochs ?? '-'} · Dataset: {job.dataset_id}
                          </div>
                        </div>
                      ))}
                    </div>
                  ) : (
                    <p className="font-mono text-muted-foreground">No training history yet.</p>
                  )}
                </div>

                <div className="bg-card rounded-lg border border-border p-6">
                  <div className="flex items-center gap-3 mb-4">
                    <Download className="w-5 h-5 text-accent" />
                    <h3 className="text-foreground">Model Registry</h3>
                  </div>
                  {models.length ? (
                    <div className="space-y-3">
                      {models.slice(0, 5).map((model) => (
                        <div key={model.model_id} className="border border-border rounded-lg p-3 flex items-center justify-between gap-4">
                          <div className="min-w-0">
                            <div className="font-mono text-foreground truncate" title={model.model_label || model.model_type}>
                              {model.model_label || model.model_type}
                            </div>
                            <div className="font-mono text-xs text-muted-foreground truncate" title={model.class_names.join(', ')}>
                              Classes: {model.class_names.join(', ')}
                            </div>
                            <div className="font-mono text-xs text-muted-foreground truncate" title={model.model_id}>
                              ID: {model.model_id}
                            </div>
                            <div className="font-mono text-xs text-muted-foreground">
                              Trained: {formatTrainingTimestamp(model.created_at)}
                            </div>
                          </div>
                          <a
                            href={`/api/training/models/${model.model_id}/download`}
                            className="shrink-0 px-3 py-2 border border-border rounded-lg hover:bg-muted transition-colors text-sm font-mono"
                          >
                            Download
                          </a>
                        </div>
                      ))}
                    </div>
                  ) : (
                    <p className="font-mono text-muted-foreground">No trained models available.</p>
                  )}
                </div>
              </div>
            </>
          )}

          {activeSection === 'monitoring' && (
            <div className="space-y-6">
              <div className="flex items-center justify-between">
                <div className="flex items-center gap-3">
                  <BarChart3 className="w-5 h-5 text-accent" />
                  <h2 className="text-foreground">Monitoring</h2>
                </div>
                <div className="flex items-center gap-2">
                  <button
                    onClick={() => void loadDriftTelemetry()}
                    className="flex items-center gap-2 px-3 py-2 border border-border rounded-lg hover:bg-muted transition-colors"
                  >
                    <RefreshCw className="w-4 h-4" />
                    <span className="font-mono text-sm">Refresh</span>
                  </button>
                  <button
                    onClick={() => {
                      const payload = JSON.stringify({ events: driftEvents, summary: driftSummary }, null, 2);
                      const blob = new Blob([payload], { type: 'application/json' });
                      const url = URL.createObjectURL(blob);
                      const link = document.createElement('a');
                      link.href = url;
                      link.download = `drift-report-${new Date().toISOString().replace(/[:.]/g, '-')}.json`;
                      link.click();
                      URL.revokeObjectURL(url);
                    }}
                    className="flex items-center gap-2 px-3 py-2 border border-border rounded-lg hover:bg-muted transition-colors"
                  >
                    <Download className="w-4 h-4" />
                    <span className="font-mono text-sm">Export</span>
                  </button>
                </div>
              </div>

              {(driftError || isDriftLoading) && (
                <div
                  ref={driftErrorRef}
                  tabIndex={driftError ? -1 : undefined}
                  role={driftError ? 'alert' : 'status'}
                  aria-live={driftError ? 'assertive' : 'polite'}
                  className={`rounded-lg border px-4 py-3 outline-none focus:ring-2 focus:ring-ring ${driftError ? 'border-destructive/30 bg-destructive/10 text-destructive' : 'border-border/30 bg-muted/40 text-muted-foreground'}`}
                >
                  {driftError || 'Loading drift telemetry...'}
                </div>
              )}

              <div className="grid grid-cols-1 md:grid-cols-3 gap-4">
                <div className="bg-card rounded-lg border border-border p-4">
                  <div className="text-muted-foreground mb-2">Total Drift Events</div>
                  <div className="text-foreground text-2xl">{driftSummary?.total ?? 0}</div>
                  <div className="font-mono text-xs text-muted-foreground">Latest: {driftSummary?.latest?.severity || 'N/A'}</div>
                </div>
                <div className="bg-card rounded-lg border border-border p-4">
                  <div className="text-muted-foreground mb-2">Average Drift Score</div>
                  <div className="text-foreground text-2xl">{(driftSummary?.avg_score ?? 0).toFixed(3)}</div>
                  <div className="font-mono text-xs text-muted-foreground">Rolling mean across events</div>
                </div>
                <div className="bg-card rounded-lg border border-border p-4">
                  <div className="text-muted-foreground mb-2">Most Recent Reference</div>
                  <div className="text-foreground text-sm font-mono truncate" title={driftSummary?.latest?.reference || 'N/A'}>
                    {driftSummary?.latest?.reference || 'N/A'}
                  </div>
                  <div className="font-mono text-xs text-muted-foreground">Model: {driftSummary?.latest?.model_name || 'N/A'}</div>
                </div>
              </div>

              <div className="grid grid-cols-1 xl:grid-cols-2 gap-6">
                <div className="bg-card rounded-lg border border-border p-6">
                  <div className="flex items-center gap-3 mb-4">
                    <TrendingUp className="w-5 h-5 text-accent" />
                    <h3 className="text-foreground">Drift Score Trend</h3>
                  </div>
                  {driftTimeline.length ? (
                    <ChartContainer config={chartConfig} className="h-56 w-full">
                      <LineChart data={driftTimeline} margin={{ left: 12, right: 12 }}>
                        <CartesianGrid vertical={false} strokeDasharray="3 3" />
                        <XAxis dataKey="index" tickLine={false} axisLine={false} />
                        <YAxis tickLine={false} axisLine={false} domain={[0, 1]} />
                        <ChartTooltip cursor={false} content={<ChartTooltipContent />} />
                        <Legend verticalAlign="top" height={24} iconType="circle" itemSorter={null} />
                        <Line type="monotone" dataKey="driftScore" stroke="var(--color-driftScore)" strokeWidth={2.5} dot={{ r: 3 }} connectNulls isAnimationActive={false} />
                        <Line type="monotone" dataKey="driftAvg" stroke="var(--color-driftAvg)" strokeWidth={2} dot={false} connectNulls isAnimationActive={false} />
                      </LineChart>
                    </ChartContainer>
                  ) : (
                    <p className="font-mono text-muted-foreground">No drift telemetry recorded yet.</p>
                  )}
                </div>

                <div className="bg-card rounded-lg border border-border p-6">
                  <div className="flex items-center gap-3 mb-4">
                    <BarChart3 className="w-5 h-5 text-accent" />
                    <h3 className="text-foreground">Severity Distribution</h3>
                  </div>
                  {driftSeverityData.some((item) => item.count > 0) ? (
                    <ChartContainer config={chartConfig} className="h-56 w-full">
                      <BarChart data={driftSeverityData} margin={{ left: 12, right: 12 }}>
                        <CartesianGrid vertical={false} strokeDasharray="3 3" />
                        <XAxis dataKey="label" tickLine={false} axisLine={false} />
                        <YAxis tickLine={false} axisLine={false} />
                        <ChartTooltip cursor={false} content={<ChartTooltipContent />} />
                        <Bar dataKey="count" radius={[4, 4, 0, 0]}>
                          {driftSeverityData.map((item) => (
                            <Cell key={item.label} fill={item.fill} />
                          ))}
                        </Bar>
                      </BarChart>
                    </ChartContainer>
                  ) : (
                    <p className="font-mono text-muted-foreground">Drift severities will appear after inference activity.</p>
                  )}
                </div>
              </div>

              <div className="grid grid-cols-1 xl:grid-cols-2 gap-6">
                <div className="bg-card rounded-lg border border-border p-6">
                  <div className="flex items-center gap-3 mb-4">
                    <Activity className="w-5 h-5 text-accent" />
                    <h3 className="text-foreground">Embedding Projection (PCA)</h3>
                  </div>
                  <div className="flex items-center gap-2 mb-4">
                    <button
                      onClick={() => setProjectionMode('pca')}
                      className={`px-3 py-1.5 rounded-lg border text-xs font-mono ${
                        projectionMode === 'pca'
                          ? 'border-accent bg-accent/10 text-accent'
                          : 'border-border text-muted-foreground hover:bg-muted'
                      }`}
                    >
                      PCA
                    </button>
                    <button
                      onClick={() => setProjectionMode('tsne')}
                      className={`px-3 py-1.5 rounded-lg border text-xs font-mono ${
                        projectionMode === 'tsne'
                          ? 'border-accent bg-accent/10 text-accent'
                          : 'border-border text-muted-foreground hover:bg-muted'
                      }`}
                    >
                      t-SNE (preview)
                    </button>
                  </div>
                  {driftScatterData.length ? (
                    <ChartContainer config={chartConfig} className="h-56 w-full">
                      <ScatterChart margin={{ left: 12, right: 12 }}>
                        <CartesianGrid vertical={false} strokeDasharray="3 3" />
                        <XAxis dataKey="x" tickLine={false} axisLine={false} />
                        <YAxis dataKey="y" tickLine={false} axisLine={false} />
                        <ChartTooltip cursor={false} content={<DriftScatterTooltip />} />
                        <Scatter data={projectionMode === 'pca' ? driftScatterData : driftScatterTsneData} fill="var(--color-driftScore)" />
                      </ScatterChart>
                    </ChartContainer>
                  ) : (
                    <p className="font-mono text-muted-foreground">
                      Projection points will appear after drift scoring. t-SNE preview currently reuses PCA projections.
                    </p>
                  )}
                </div>

                <div className="bg-card rounded-lg border border-border p-6">
                  <div className="flex items-center gap-3 mb-4">
                    <Database className="w-5 h-5 text-accent" />
                    <h3 className="text-foreground">Per-model Drift Comparison</h3>
                  </div>
                  {driftModelComparison.length ? (
                    <div className="space-y-3">
                      {driftModelComparison.map((entry) => (
                        <div key={entry.model} className="border border-border rounded-lg p-3">
                          <div className="flex items-center justify-between gap-3">
                            <span className="font-mono text-foreground truncate" title={entry.model}>{entry.model}</span>
                            <span className="font-mono text-xs text-muted-foreground">{entry.count} events</span>
                          </div>
                          <div className="font-mono text-xs text-muted-foreground mt-2">
                            Avg Score: {entry.avgScore.toFixed(3)} · High: {entry.high} · Medium: {entry.medium} · Low: {entry.low}
                          </div>
                        </div>
                      ))}
                    </div>
                  ) : (
                    <p className="font-mono text-muted-foreground">Per-model drift stats will appear after inference activity.</p>
                  )}
                </div>
              </div>

              <div className="bg-card rounded-lg border border-border p-6">
                <div className="flex items-center gap-3 mb-4">
                  <History className="w-5 h-5 text-accent" />
                  <h3 className="text-foreground">Recent Drift Events</h3>
                </div>
                {driftEvents.length ? (
                  <div className="space-y-3">
                    {driftEvents.slice(0, 6).map((event) => (
                      <div key={event.timestamp} className="border border-border rounded-lg p-3">
                        <div className="flex items-center justify-between gap-3">
                          <span className="font-mono text-sm text-foreground">{event.severity}</span>
                          <span className="font-mono text-xs text-muted-foreground">{event.timestamp}</span>
                        </div>
                        <div className="font-mono text-xs text-muted-foreground mt-2 truncate" title={event.status}>
                          {event.status}
                        </div>
                        <div className="font-mono text-xs text-muted-foreground">Score: {event.score.toFixed(3)} · Distance: {event.distance ?? 'N/A'}</div>
                        <div className="font-mono text-xs text-muted-foreground truncate" title={event.reference || 'N/A'}>
                          Reference: {event.reference || 'N/A'}
                        </div>
                      </div>
                    ))}
                  </div>
                ) : (
                  <p className="font-mono text-muted-foreground">No drift events recorded yet.</p>
                )}
              </div>
            </div>
          )}

          {activeSection === 'logs' && <SecurityLogsPanel />}
        </div>
      </div>
    </div>
  );
}
