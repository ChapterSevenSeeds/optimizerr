/* eslint-disable */
/* tslint:disable */
// @ts-nocheck
/*
 * ---------------------------------------------------------------
 * ## THIS FILE WAS GENERATED VIA SWAGGER-TYPESCRIPT-API        ##
 * ##                                                           ##
 * ## AUTHOR: acacode                                           ##
 * ## SOURCE: https://github.com/acacode/swagger-typescript-api ##
 * ---------------------------------------------------------------
 */

/** HTTPValidationError */
export interface HTTPValidationError {
  /** Detail */
  detail?: ValidationError[];
}

/** JobContract */
export interface JobContract {
  /** Display Name */
  display_name: string;
  /** Error String */
  error_string?: string | null;
  /**
   * File Id
   * @default 0
   */
  file_id?: number;
  /**
   * File Revision
   * @default 0
   */
  file_revision?: number;
  /** Id */
  id: number;
  /** Next Retry At */
  next_retry_at?: string | null;
  /** Output Path */
  output_path: string;
  /** Processing Tries */
  processing_tries: number;
  progress?: ProgressContract | null;
  /** Source Path */
  source_path: string;
  /** State */
  state:
    | "pending"
    | "queued"
    | "uploading"
    | "transcoding"
    | "downloading"
    | "finished"
    | "failed"
    | "skipped"
    | "blocked"
    | "cancelled";
  /** Worker Id */
  worker_id?: number | null;
  /** Worker Name */
  worker_name?: string | null;
}

/** LibraryContract */
export interface LibraryContract {
  /** Available */
  available: boolean;
  /** Id */
  id: number;
  /** Name */
  name: string;
  /** Path */
  path: string;
}

/** LibraryCreate */
export interface LibraryCreate {
  /** Name */
  name?: string | null;
  /**
   * Path
   * @minLength 1
   * @maxLength 4000
   */
  path: string;
}

/** MessageResponse */
export interface MessageResponse {
  /** Message */
  message: string;
}

/** NotificationContract */
export interface NotificationContract {
  /** Enabled */
  enabled: boolean;
  /** Id */
  id: number;
  /** Name */
  name: string;
  /** Url Masked */
  url_masked: string;
  /** Url Set */
  url_set: boolean;
}

/** NotificationCreate */
export interface NotificationCreate {
  /**
   * Enabled
   * @default true
   */
  enabled?: boolean;
  /**
   * Name
   * @minLength 1
   * @maxLength 100
   */
  name: string;
  /**
   * Url
   * @minLength 1
   * @maxLength 1000
   */
  url: string;
}

/** NotificationTestResult */
export interface NotificationTestResult {
  /** Message */
  message: string;
  /** Ok */
  ok: boolean;
}

/** NotificationUpdate */
export interface NotificationUpdate {
  /** Enabled */
  enabled?: boolean | null;
  /** Name */
  name?: string | null;
  /** Url */
  url?: string | null;
}

/** OutputDirectoryContract */
export interface OutputDirectoryContract {
  /** Available */
  available: boolean;
  /** Configured */
  configured: boolean;
  /** Path */
  path?: string | null;
}

/** OutputDirectoryUpdate */
export interface OutputDirectoryUpdate {
  /**
   * Path
   * @minLength 1
   * @maxLength 4000
   */
  path: string;
}

/** ProgressContract */
export interface ProgressContract {
  /** Eta Seconds */
  eta_seconds: number | null;
  /** Percent */
  percent: number | null;
  /** Processed */
  processed: number;
  /** Total */
  total: number;
  /** Unit */
  unit: "bytes" | "seconds";
}

/** SettingsContract */
export interface SettingsContract {
  /**
   * Transfer Limit Kbps
   * Global transfer limit in KiB/s. 0 means unlimited.
   * @min 0
   */
  transfer_limit_kbps: number;
}

/** StatsResponseContract */
export interface StatsResponseContract {
  /**
   * Generated At
   * @format date-time
   */
  generated_at: string;
  /** Jobs */
  jobs: JobContract[];
  /**
   * Total Finished Jobs
   * @default 0
   */
  total_finished_jobs?: number;
  /** Transfer Limit Kbps */
  transfer_limit_kbps: number;
  /** Workers */
  workers: WorkerContract[];
}

/** ValidationError */
export interface ValidationError {
  /** Context */
  ctx?: object;
  /** Input */
  input?: any;
  /** Location */
  loc: (string | number)[];
  /** Message */
  msg: string;
  /** Error Type */
  type: string;
}

/** WorkerContract */
export interface WorkerContract {
  /** Api Key Set */
  api_key_set: boolean;
  /** Current Job Id */
  current_job_id?: number | null;
  /** Enabled */
  enabled: boolean;
  /** Free Disk Bytes */
  free_disk_bytes?: number | null;
  /** Id */
  id: number;
  /** Last Error */
  last_error?: string | null;
  /** Last Seen At */
  last_seen_at?: string | null;
  /** Name */
  name: string;
  /** Online */
  online: boolean;
  /** Protocol Ok */
  protocol_ok?: boolean | null;
  /** Url */
  url: string;
  /** Version */
  version?: string | null;
}

/** WorkerCreate */
export interface WorkerCreate {
  /**
   * Api Key
   * @minLength 8
   * @maxLength 500
   */
  api_key: string;
  /**
   * Enabled
   * @default true
   */
  enabled?: boolean;
  /**
   * Name
   * @minLength 1
   * @maxLength 100
   */
  name: string;
  /**
   * Url
   * @minLength 1
   * @maxLength 500
   */
  url: string;
}

/** WorkerJobSpec */
export interface WorkerJobSpec {
  /**
   * Duration Seconds
   * @min 0
   */
  duration_seconds: number;
  /** Is Hdr */
  is_hdr: boolean;
  /**
   * Profile
   * @default "1080p-v1"
   */
  profile?: "1080p-v1";
  /** Source Mtime Ns */
  source_mtime_ns: number;
  /**
   * Source Name
   * @default "source"
   */
  source_name?: string;
  /**
   * Source Size Bytes
   * @min 0
   */
  source_size_bytes: number;
}

/** WorkerJobStatus */
export interface WorkerJobStatus {
  /** Attempt Id */
  attempt_id: string;
  /** Error String */
  error_string?: string | null;
  progress?: ProgressContract | null;
  /**
   * Received Bytes
   * @default 0
   */
  received_bytes?: number;
  /** Result Size Bytes */
  result_size_bytes?: number | null;
  /** State */
  state: "receiving" | "transcoding" | "transcoded" | "failed";
}

/** WorkerStatusResponse */
export interface WorkerStatusResponse {
  /** Free Disk Bytes */
  free_disk_bytes: number;
  job?: WorkerJobStatus | null;
  /** Protocol Version */
  protocol_version: number;
  /** Version */
  version: string;
  /** Worker Name */
  worker_name: string;
}

/** WorkerTestResult */
export interface WorkerTestResult {
  /** Free Disk Bytes */
  free_disk_bytes?: number | null;
  /** Message */
  message: string;
  /** Ok */
  ok: boolean;
  /** Version */
  version?: string | null;
}

/** WorkerUpdate */
export interface WorkerUpdate {
  /** Api Key */
  api_key?: string | null;
  /** Enabled */
  enabled?: boolean | null;
  /** Name */
  name?: string | null;
  /** Url */
  url?: string | null;
}

/** WorkerUploadResponse */
export interface WorkerUploadResponse {
  /** Received Bytes */
  received_bytes: number;
  /** State */
  state: "receiving" | "transcoding" | "transcoded" | "failed";
}

export type ServerHealthData = MessageResponse;

export type GetJobData = JobContract;

export type RetryJobData = MessageResponse;

/** Response Listlibraries */
export type ListLibrariesData = LibraryContract[];

export type CreateLibraryData = LibraryContract;

export type DeleteLibraryData = any;

/** Response Listnotifications */
export type ListNotificationsData = NotificationContract[];

export type CreateNotificationData = NotificationContract;

export type DeleteNotificationData = any;

export type UpdateNotificationData = NotificationContract;

export type TestNotificationData = NotificationTestResult;

export type GetOutputDirectoryData = OutputDirectoryContract;

export type UpdateOutputDirectoryData = OutputDirectoryContract;

export type GetSettingsData = SettingsContract;

export type UpdateSettingsData = SettingsContract;

export type GetStatsData = StatsResponseContract;

/** Response Listworkers */
export type ListWorkersData = WorkerContract[];

export type CreateWorkerData = WorkerContract;

export type DeleteWorkerData = any;

export type UpdateWorkerData = WorkerContract;

export type TestWorkerData = WorkerTestResult;

/** Response Workerhealth */
export type WorkerHealthData = Record<string, string>;

export type WorkerCancelJobData = any;

export type WorkerGetJobData = WorkerJobStatus;

export type WorkerCreateJobData = WorkerJobStatus;

/** @format binary */
export type WorkerDownloadResultChunkData = File;

export type WorkerUploadSourceChunkData = WorkerUploadResponse;

export type WorkerGetStatusData = WorkerStatusResponse;

export type QueryParamsType = Record<string | number, any>;
export type ResponseFormat = keyof Omit<Body, "body" | "bodyUsed">;

export interface FullRequestParams extends Omit<RequestInit, "body"> {
  /** set parameter to `true` for call `securityWorker` for this request */
  secure?: boolean;
  /** request path */
  path: string;
  /** content type of request body */
  type?: ContentType;
  /** query params */
  query?: QueryParamsType;
  /** format of response (i.e. response.json() -> format: "json") */
  format?: ResponseFormat;
  /** request body */
  body?: unknown;
  /** base url */
  baseUrl?: string;
  /** request cancellation token */
  cancelToken?: CancelToken;
}

export type RequestParams = Omit<
  FullRequestParams,
  "body" | "method" | "query" | "path"
>;

export interface ApiConfig<SecurityDataType = unknown> {
  baseUrl?: string;
  baseApiParams?: Omit<RequestParams, "baseUrl" | "cancelToken" | "signal">;
  securityWorker?: (
    securityData: SecurityDataType | null,
  ) => Promise<RequestParams | void> | RequestParams | void;
  customFetch?: typeof fetch;
}

export interface HttpResponse<D extends unknown, E extends unknown = unknown>
  extends Response {
  data: D;
  error: E;
}

type CancelToken = Symbol | string | number;

export type ContentType =
  | "application/json"
  | "application/vnd.api+json"
  | "multipart/form-data"
  | "application/x-www-form-urlencoded"
  | "text/plain";

export class HttpClient<SecurityDataType = unknown> {
  public baseUrl: string = "";
  private securityData: SecurityDataType | null = null;
  private securityWorker?: ApiConfig<SecurityDataType>["securityWorker"];
  private abortControllers = new Map<CancelToken, AbortController>();
  private customFetch = (...fetchParams: Parameters<typeof fetch>) =>
    fetch(...fetchParams);

  private baseApiParams: RequestParams = {
    credentials: "same-origin",
    headers: {},
    redirect: "follow",
    referrerPolicy: "no-referrer",
  };

  constructor(apiConfig: ApiConfig<SecurityDataType> = {}) {
    Object.assign(this, apiConfig);
  }

  public setSecurityData = (data: SecurityDataType | null) => {
    this.securityData = data;
  };

  protected encodeQueryParam(key: string, value: any) {
    const encodedKey = encodeURIComponent(key);
    return `${encodedKey}=${encodeURIComponent(typeof value === "number" ? value : `${value}`)}`;
  }

  protected addQueryParam(query: QueryParamsType, key: string) {
    return this.encodeQueryParam(key, query[key]);
  }

  protected addArrayQueryParam(query: QueryParamsType, key: string) {
    const value = query[key];
    return value.map((v: any) => this.encodeQueryParam(key, v)).join("&");
  }

  protected toQueryString(rawQuery?: QueryParamsType): string {
    const query = rawQuery || {};
    const keys = Object.keys(query).filter(
      (key) => "undefined" !== typeof query[key],
    );
    return keys
      .map((key) =>
        Array.isArray(query[key])
          ? this.addArrayQueryParam(query, key)
          : this.addQueryParam(query, key),
      )
      .join("&");
  }

  protected addQueryParams(rawQuery?: QueryParamsType): string {
    const queryString = this.toQueryString(rawQuery);
    return queryString ? `?${queryString}` : "";
  }

  private contentFormatters: Record<ContentType, (input: any) => any> = {
    ["application/json"]: (input: any) =>
      input !== null && (typeof input === "object" || typeof input === "string")
        ? JSON.stringify(input)
        : input,
    ["application/vnd.api+json"]: (input: any) =>
      input !== null && (typeof input === "object" || typeof input === "string")
        ? JSON.stringify(input)
        : input,
    ["text/plain"]: (input: any) =>
      input !== null && typeof input !== "string"
        ? JSON.stringify(input)
        : input,
    ["multipart/form-data"]: (input: any) => {
      if (input instanceof FormData) {
        return input;
      }

      return Object.keys(input || {}).reduce((formData, key) => {
        const property = input[key];
        formData.append(
          key,
          property instanceof Blob
            ? property
            : typeof property === "object" && property !== null
              ? JSON.stringify(property)
              : `${property}`,
        );
        return formData;
      }, new FormData());
    },
    ["application/x-www-form-urlencoded"]: (input: any) =>
      this.toQueryString(input),
  };

  protected mergeRequestParams(
    params1: RequestParams,
    params2?: RequestParams,
  ): RequestParams {
    return {
      ...this.baseApiParams,
      ...params1,
      ...(params2 || {}),
      headers: {
        ...(this.baseApiParams.headers || {}),
        ...(params1.headers || {}),
        ...((params2 && params2.headers) || {}),
      },
    };
  }

  protected createAbortSignal = (
    cancelToken: CancelToken,
  ): AbortSignal | undefined => {
    if (this.abortControllers.has(cancelToken)) {
      const abortController = this.abortControllers.get(cancelToken);
      if (abortController) {
        return abortController.signal;
      }
      return void 0;
    }

    const abortController = new AbortController();
    this.abortControllers.set(cancelToken, abortController);
    return abortController.signal;
  };

  public abortRequest = (cancelToken: CancelToken) => {
    const abortController = this.abortControllers.get(cancelToken);

    if (abortController) {
      abortController.abort();
      this.abortControllers.delete(cancelToken);
    }
  };

  public request = async <T = any, E = any>({
    body,
    secure,
    path,
    type,
    query,
    format,
    baseUrl,
    cancelToken,
    ...params
  }: FullRequestParams): Promise<HttpResponse<T, E>> => {
    const secureParams =
      ((typeof secure === "boolean" ? secure : this.baseApiParams.secure) &&
        this.securityWorker &&
        (await this.securityWorker(this.securityData))) ||
      {};
    const requestParams = this.mergeRequestParams(params, secureParams);
    const queryString = query && this.toQueryString(query);
    const payloadFormatter = this.contentFormatters[type || "application/json"];
    const responseFormat = format || requestParams.format;

    return this.customFetch(
      `${baseUrl || this.baseUrl || ""}${path}${queryString ? `?${queryString}` : ""}`,
      {
        ...requestParams,
        headers: {
          ...(requestParams.headers || {}),
          ...(type && type !== "multipart/form-data"
            ? { "Content-Type": type }
            : {}),
        },
        signal:
          (cancelToken
            ? this.createAbortSignal(cancelToken)
            : requestParams.signal) || null,
        body:
          typeof body === "undefined" || body === null
            ? null
            : payloadFormatter(body),
      },
    ).then(async (response) => {
      const r = response as HttpResponse<T, E>;
      r.data = null as unknown as T;
      r.error = null as unknown as E;

      const responseToParse = responseFormat ? response.clone() : response;
      const data = !responseFormat
        ? r
        : await responseToParse[responseFormat]()
            .then((data) => {
              if (r.ok) {
                r.data = data;
              } else {
                r.error = data;
              }
              return r;
            })
            .catch((e) => {
              r.error = e;
              return r;
            });

      if (cancelToken) {
        this.abortControllers.delete(cancelToken);
      }

      if (!response.ok) throw data;
      return data;
    });
  };
}

/**
 * @title Optimizerr API
 * @version 2.0.0
 *
 * Server UI/control API and worker transfer/execution protocol.
 */
export class OptimizerrApi<
  SecurityDataType extends unknown,
> extends HttpClient<SecurityDataType> {
  api = {
    /**
     * No description
     *
     * @name ServerHealth
     * @summary Health
     * @request GET:/api/health
     */
    serverHealth: (params: RequestParams = {}) =>
      this.request<ServerHealthData, any>({
        path: `/api/health`,
        method: "GET",
        format: "json",
        ...params,
      }),

    /**
     * No description
     *
     * @name GetJob
     * @summary Get Job
     * @request GET:/api/jobs/{job_id}
     */
    getJob: (jobId: number, params: RequestParams = {}) =>
      this.request<GetJobData, HTTPValidationError>({
        path: `/api/jobs/${jobId}`,
        method: "GET",
        format: "json",
        ...params,
      }),

    /**
     * No description
     *
     * @name RetryJob
     * @summary Retry Job
     * @request POST:/api/jobs/{job_id}/retry
     */
    retryJob: (jobId: number, params: RequestParams = {}) =>
      this.request<RetryJobData, HTTPValidationError>({
        path: `/api/jobs/${jobId}/retry`,
        method: "POST",
        format: "json",
        ...params,
      }),

    /**
     * No description
     *
     * @name ListLibraries
     * @summary List Libraries
     * @request GET:/api/libraries
     */
    listLibraries: (params: RequestParams = {}) =>
      this.request<ListLibrariesData, any>({
        path: `/api/libraries`,
        method: "GET",
        format: "json",
        ...params,
      }),

    /**
     * No description
     *
     * @name CreateLibrary
     * @summary Create Library
     * @request POST:/api/libraries
     */
    createLibrary: (data: LibraryCreate, params: RequestParams = {}) =>
      this.request<CreateLibraryData, HTTPValidationError>({
        path: `/api/libraries`,
        method: "POST",
        body: data,
        type: "application/json",
        format: "json",
        ...params,
      }),

    /**
     * No description
     *
     * @name DeleteLibrary
     * @summary Delete Library
     * @request DELETE:/api/libraries/{library_id}
     */
    deleteLibrary: (libraryId: number, params: RequestParams = {}) =>
      this.request<DeleteLibraryData, HTTPValidationError>({
        path: `/api/libraries/${libraryId}`,
        method: "DELETE",
        ...params,
      }),

    /**
     * No description
     *
     * @name ListNotifications
     * @summary List Notifications
     * @request GET:/api/notifications
     */
    listNotifications: (params: RequestParams = {}) =>
      this.request<ListNotificationsData, any>({
        path: `/api/notifications`,
        method: "GET",
        format: "json",
        ...params,
      }),

    /**
     * No description
     *
     * @name CreateNotification
     * @summary Create Notification
     * @request POST:/api/notifications
     */
    createNotification: (
      data: NotificationCreate,
      params: RequestParams = {},
    ) =>
      this.request<CreateNotificationData, HTTPValidationError>({
        path: `/api/notifications`,
        method: "POST",
        body: data,
        type: "application/json",
        format: "json",
        ...params,
      }),

    /**
     * No description
     *
     * @name DeleteNotification
     * @summary Delete Notification
     * @request DELETE:/api/notifications/{target_id}
     */
    deleteNotification: (targetId: number, params: RequestParams = {}) =>
      this.request<DeleteNotificationData, HTTPValidationError>({
        path: `/api/notifications/${targetId}`,
        method: "DELETE",
        ...params,
      }),

    /**
     * No description
     *
     * @name UpdateNotification
     * @summary Update Notification
     * @request PATCH:/api/notifications/{target_id}
     */
    updateNotification: (
      targetId: number,
      data: NotificationUpdate,
      params: RequestParams = {},
    ) =>
      this.request<UpdateNotificationData, HTTPValidationError>({
        path: `/api/notifications/${targetId}`,
        method: "PATCH",
        body: data,
        type: "application/json",
        format: "json",
        ...params,
      }),

    /**
     * No description
     *
     * @name TestNotification
     * @summary Test Notification
     * @request POST:/api/notifications/{target_id}/test
     */
    testNotification: (targetId: number, params: RequestParams = {}) =>
      this.request<TestNotificationData, HTTPValidationError>({
        path: `/api/notifications/${targetId}/test`,
        method: "POST",
        format: "json",
        ...params,
      }),

    /**
     * No description
     *
     * @name GetOutputDirectory
     * @summary Get Output Directory
     * @request GET:/api/output-directory
     */
    getOutputDirectory: (params: RequestParams = {}) =>
      this.request<GetOutputDirectoryData, any>({
        path: `/api/output-directory`,
        method: "GET",
        format: "json",
        ...params,
      }),

    /**
     * No description
     *
     * @name UpdateOutputDirectory
     * @summary Update Output Directory
     * @request PUT:/api/output-directory
     */
    updateOutputDirectory: (
      data: OutputDirectoryUpdate,
      params: RequestParams = {},
    ) =>
      this.request<UpdateOutputDirectoryData, HTTPValidationError>({
        path: `/api/output-directory`,
        method: "PUT",
        body: data,
        type: "application/json",
        format: "json",
        ...params,
      }),

    /**
     * No description
     *
     * @name GetSettings
     * @summary Get Settings
     * @request GET:/api/settings
     */
    getSettings: (params: RequestParams = {}) =>
      this.request<GetSettingsData, any>({
        path: `/api/settings`,
        method: "GET",
        format: "json",
        ...params,
      }),

    /**
     * No description
     *
     * @name UpdateSettings
     * @summary Update Settings
     * @request PUT:/api/settings
     */
    updateSettings: (data: SettingsContract, params: RequestParams = {}) =>
      this.request<UpdateSettingsData, HTTPValidationError>({
        path: `/api/settings`,
        method: "PUT",
        body: data,
        type: "application/json",
        format: "json",
        ...params,
      }),

    /**
     * No description
     *
     * @name GetStats
     * @summary Get the current queue, jobs, workers and transfer settings
     * @request GET:/api/stats
     */
    getStats: (params: RequestParams = {}) =>
      this.request<GetStatsData, any>({
        path: `/api/stats`,
        method: "GET",
        format: "json",
        ...params,
      }),

    /**
     * No description
     *
     * @name ListWorkers
     * @summary List Workers
     * @request GET:/api/workers
     */
    listWorkers: (params: RequestParams = {}) =>
      this.request<ListWorkersData, any>({
        path: `/api/workers`,
        method: "GET",
        format: "json",
        ...params,
      }),

    /**
     * No description
     *
     * @name CreateWorker
     * @summary Create Worker
     * @request POST:/api/workers
     */
    createWorker: (data: WorkerCreate, params: RequestParams = {}) =>
      this.request<CreateWorkerData, HTTPValidationError>({
        path: `/api/workers`,
        method: "POST",
        body: data,
        type: "application/json",
        format: "json",
        ...params,
      }),

    /**
     * No description
     *
     * @name DeleteWorker
     * @summary Delete Worker
     * @request DELETE:/api/workers/{worker_id}
     */
    deleteWorker: (workerId: number, params: RequestParams = {}) =>
      this.request<DeleteWorkerData, HTTPValidationError>({
        path: `/api/workers/${workerId}`,
        method: "DELETE",
        ...params,
      }),

    /**
     * No description
     *
     * @name UpdateWorker
     * @summary Update Worker
     * @request PATCH:/api/workers/{worker_id}
     */
    updateWorker: (
      workerId: number,
      data: WorkerUpdate,
      params: RequestParams = {},
    ) =>
      this.request<UpdateWorkerData, HTTPValidationError>({
        path: `/api/workers/${workerId}`,
        method: "PATCH",
        body: data,
        type: "application/json",
        format: "json",
        ...params,
      }),

    /**
     * No description
     *
     * @name TestWorker
     * @summary Test Worker
     * @request POST:/api/workers/{worker_id}/test
     */
    testWorker: (workerId: number, params: RequestParams = {}) =>
      this.request<TestWorkerData, HTTPValidationError>({
        path: `/api/workers/${workerId}/test`,
        method: "POST",
        format: "json",
        ...params,
      }),
  };
  healthz = {
    /**
     * No description
     *
     * @name WorkerHealth
     * @summary Health
     * @request GET:/healthz
     * @secure
     */
    workerHealth: (params: RequestParams = {}) =>
      this.request<WorkerHealthData, any>({
        path: `/healthz`,
        method: "GET",
        secure: true,
        format: "json",
        ...params,
      }),
  };
  v1 = {
    /**
     * No description
     *
     * @name WorkerCancelJob
     * @summary Cancel Job
     * @request DELETE:/v1/jobs/{attempt_id}
     * @secure
     */
    workerCancelJob: (attemptId: string, params: RequestParams = {}) =>
      this.request<WorkerCancelJobData, HTTPValidationError>({
        path: `/v1/jobs/${attemptId}`,
        method: "DELETE",
        secure: true,
        ...params,
      }),

    /**
     * No description
     *
     * @name WorkerGetJob
     * @summary Get Job
     * @request GET:/v1/jobs/{attempt_id}
     * @secure
     */
    workerGetJob: (attemptId: string, params: RequestParams = {}) =>
      this.request<WorkerGetJobData, HTTPValidationError>({
        path: `/v1/jobs/${attemptId}`,
        method: "GET",
        secure: true,
        format: "json",
        ...params,
      }),

    /**
     * No description
     *
     * @name WorkerCreateJob
     * @summary Create Job
     * @request PUT:/v1/jobs/{attempt_id}
     * @secure
     */
    workerCreateJob: (
      attemptId: string,
      data: WorkerJobSpec,
      params: RequestParams = {},
    ) =>
      this.request<WorkerCreateJobData, HTTPValidationError>({
        path: `/v1/jobs/${attemptId}`,
        method: "PUT",
        body: data,
        secure: true,
        type: "application/json",
        format: "json",
        ...params,
      }),

    /**
     * No description
     *
     * @name WorkerDownloadResultChunk
     * @summary Download Result Chunk
     * @request GET:/v1/jobs/{attempt_id}/result
     * @secure
     */
    workerDownloadResultChunk: (
      attemptId: string,
      params: RequestParams = {},
    ) =>
      this.request<WorkerDownloadResultChunkData, HTTPValidationError>({
        path: `/v1/jobs/${attemptId}/result`,
        method: "GET",
        secure: true,
        ...params,
      }),

    /**
     * No description
     *
     * @name WorkerUploadSourceChunk
     * @summary Upload Source Chunk
     * @request PUT:/v1/jobs/{attempt_id}/source
     * @secure
     */
    workerUploadSourceChunk: (
      attemptId: string,
      query: {
        /** Offset */
        offset: number;
      },
      data: File,
      params: RequestParams = {},
    ) =>
      this.request<WorkerUploadSourceChunkData, HTTPValidationError>({
        path: `/v1/jobs/${attemptId}/source`,
        method: "PUT",
        query: query,
        body: data,
        secure: true,
        format: "json",
        ...params,
      }),

    /**
     * No description
     *
     * @name WorkerGetStatus
     * @summary Get Status
     * @request GET:/v1/status
     * @secure
     */
    workerGetStatus: (params: RequestParams = {}) =>
      this.request<WorkerGetStatusData, any>({
        path: `/v1/status`,
        method: "GET",
        secure: true,
        format: "json",
        ...params,
      }),
  };
}
