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

/**
 * DeviceStats
 * The load of a CPU or GPU, and of the memory it uses.
 */
export interface DeviceStats {
  /** Percent */
  percent: number;
  /** Temperature */
  temperature: number | null;
  /** Memory Used Bytes */
  memory_used_bytes: number;
  /** Memory Total Bytes */
  memory_total_bytes: number;
}

/** FileMove */
export interface FileMove {
  /** To */
  to: "up" | "down" | "top" | "bottom";
}

/** FileRequeue */
export interface FileRequeue {
  /** To */
  to: "top" | "bottom";
}

/** HTTPValidationError */
export interface HTTPValidationError {
  /** Detail */
  detail?: ValidationError[];
}

/** LibraryInfo */
export interface LibraryInfo {
  /** Id */
  id: number;
  /** Name */
  name: string;
  /** Path */
  path: string;
  /** Available */
  available: boolean;
  /** Video Count */
  video_count: number;
  /** Folder Count */
  folder_count: number;
  /** Size Bytes */
  size_bytes: number;
}

/** LibraryInput */
export interface LibraryInput {
  /** Name */
  name: string;
  /** Path */
  path: string;
}

/** MediaFileInfo */
export interface MediaFileInfo {
  /** Id */
  id: number;
  /** Path */
  path: string;
  /** Size Bytes */
  size_bytes: number;
  /** Error */
  error: string | null;
  /** Updated At */
  updated_at: number;
  /** Processing Seconds */
  processing_seconds: number | null;
}

/** MediaFileList */
export interface MediaFileList {
  /** Total */
  total: number;
  /** Pages */
  pages: number;
  /** Files */
  files: MediaFileInfo[];
}

/** NotificationInfo */
export interface NotificationInfo {
  /** Id */
  id: number;
  /** Name */
  name: string;
  /** Url Masked */
  url_masked: string;
  /** Enabled */
  enabled: boolean;
}

/** NotificationInput */
export interface NotificationInput {
  /**
   * Name
   * @minLength 1
   * @maxLength 100
   */
  name: string;
  /** Url */
  url?: string | null;
  /**
   * Enabled
   * @default true
   */
  enabled?: boolean;
}

/** NotificationTestResult */
export interface NotificationTestResult {
  /** Ok */
  ok: boolean;
  /** Message */
  message: string;
}

/** SettingsInfo */
export interface SettingsInfo {
  /**
   * Transfer Limit Kbps
   * @min 0
   */
  transfer_limit_kbps: number;
  /**
   * Scan Interval Seconds
   * @exclusiveMin 0
   */
  scan_interval_seconds: number;
  /**
   * Settle Seconds
   * @min 0
   */
  settle_seconds: number;
  /** Start Workers Automatically */
  start_workers_automatically: boolean;
  /** Workers Started */
  workers_started: boolean;
  /** Output Dir */
  output_dir: string;
  /** Output Dir Available */
  output_dir_available: boolean;
}

/** SettingsInput */
export interface SettingsInput {
  /**
   * Transfer Limit Kbps
   * @min 0
   */
  transfer_limit_kbps: number;
  /**
   * Scan Interval Seconds
   * @exclusiveMin 0
   */
  scan_interval_seconds: number;
  /**
   * Settle Seconds
   * @min 0
   */
  settle_seconds: number;
  /** Start Workers Automatically */
  start_workers_automatically: boolean;
}

/** ValidationError */
export interface ValidationError {
  /** Location */
  loc: (string | number)[];
  /** Message */
  msg: string;
  /** Error Type */
  type: string;
  /** Input */
  input?: any;
  /** Context */
  ctx?: object;
}

/** WorkerInfo */
export interface WorkerInfo {
  /** Id */
  id: number;
  /** Name */
  name: string;
  /** Url */
  url: string;
  /** Enabled */
  enabled: boolean;
  /** Paused */
  paused: boolean;
  /** Online */
  online: boolean;
  /** Error */
  error: string | null;
  /** Encoder */
  encoder: string | null;
  /** Free Disk Bytes */
  free_disk_bytes: number | null;
  stats: WorkerStats | null;
  job: WorkerJobInfo | null;
}

/** WorkerInput */
export interface WorkerInput {
  /**
   * Name
   * @minLength 1
   * @maxLength 100
   */
  name: string;
  /**
   * Url
   * @pattern ^https?://[^/\s]+
   */
  url: string;
  /** Api Key */
  api_key?: string | null;
  /**
   * Enabled
   * @default false
   */
  enabled?: boolean;
}

/** WorkerJobInfo */
export interface WorkerJobInfo {
  /** Path */
  path: string;
  /** Size Bytes */
  size_bytes: number;
  /** Step */
  step: string;
  /** Progress */
  progress: number;
  /** Eta Seconds */
  eta_seconds: number | null;
}

/** WorkerStats */
export interface WorkerStats {
  /** The load of a CPU or GPU, and of the memory it uses. */
  cpu: DeviceStats;
  gpu: DeviceStats | null;
}

/** Response List Libraries */
export type ListLibrariesData = LibraryInfo[];

export type CreateLibraryData = LibraryInfo;

export type DeleteLibraryData = any;

export type ListFilesData = MediaFileList;

export type FinishFileData = any;

export type MoveFileData = any;

export type RequeueFileData = any;

/** Response List Notifications */
export type ListNotificationsData = NotificationInfo[];

export type CreateNotificationData = NotificationInfo;

export type UpdateNotificationData = NotificationInfo;

export type DeleteNotificationData = any;

export type TestNotificationData = NotificationTestResult;

export type GetSettingsData = SettingsInfo;

export type UpdateSettingsData = SettingsInfo;

/** Response List Workers */
export type ListWorkersData = WorkerInfo[];

export type CreateWorkerData = WorkerInfo;

export type StartWorkersData = any;

export type UpdateWorkerData = WorkerInfo;

export type DeleteWorkerData = any;

export type PauseWorkerData = any;

export type ResumeWorkerData = any;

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
 */
export class OptimizerrApi<
  SecurityDataType extends unknown,
> extends HttpClient<SecurityDataType> {
  api = {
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
    createLibrary: (data: LibraryInput, params: RequestParams = {}) =>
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
     * @description A page of the files with a status: the queue in order, anything else newest first.
     *
     * @name ListFiles
     * @summary List Files
     * @request GET:/api/files
     */
    listFiles: (
      query: {
        /** Status */
        status: "queued" | "processing" | "finished" | "errored";
        /**
         * Search
         * @default ""
         */
        search?: string;
        /**
         * Page
         * @min 1
         * @default 1
         */
        page?: number;
      },
      params: RequestParams = {},
    ) =>
      this.request<ListFilesData, HTTPValidationError>({
        path: `/api/files`,
        method: "GET",
        query: query,
        format: "json",
        ...params,
      }),

    /**
     * @description Mark a queued file as finished without processing it.
     *
     * @name FinishFile
     * @summary Finish File
     * @request POST:/api/files/{file_id}/finish
     */
    finishFile: (fileId: number, params: RequestParams = {}) =>
      this.request<FinishFileData, HTTPValidationError>({
        path: `/api/files/${fileId}/finish`,
        method: "POST",
        ...params,
      }),

    /**
     * @description Move a file within the queue.
     *
     * @name MoveFile
     * @summary Move File
     * @request POST:/api/files/{file_id}/move
     */
    moveFile: (fileId: number, data: FileMove, params: RequestParams = {}) =>
      this.request<MoveFileData, HTTPValidationError>({
        path: `/api/files/${fileId}/move`,
        method: "POST",
        body: data,
        type: "application/json",
        ...params,
      }),

    /**
     * @description Queue a finished or errored file again. Its result replaces the existing one.
     *
     * @name RequeueFile
     * @summary Requeue File
     * @request POST:/api/files/{file_id}/requeue
     */
    requeueFile: (
      fileId: number,
      data: FileRequeue,
      params: RequestParams = {},
    ) =>
      this.request<RequeueFileData, HTTPValidationError>({
        path: `/api/files/${fileId}/requeue`,
        method: "POST",
        body: data,
        type: "application/json",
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
    createNotification: (data: NotificationInput, params: RequestParams = {}) =>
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
     * @name UpdateNotification
     * @summary Update Notification
     * @request PUT:/api/notifications/{target_id}
     */
    updateNotification: (
      targetId: number,
      data: NotificationInput,
      params: RequestParams = {},
    ) =>
      this.request<UpdateNotificationData, HTTPValidationError>({
        path: `/api/notifications/${targetId}`,
        method: "PUT",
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
    updateSettings: (data: SettingsInput, params: RequestParams = {}) =>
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
    createWorker: (data: WorkerInput, params: RequestParams = {}) =>
      this.request<CreateWorkerData, HTTPValidationError>({
        path: `/api/workers`,
        method: "POST",
        body: data,
        type: "application/json",
        format: "json",
        ...params,
      }),

    /**
     * @description Start handing out files, if that did not happen automatically.
     *
     * @name StartWorkers
     * @summary Start Workers
     * @request POST:/api/workers/start
     */
    startWorkers: (params: RequestParams = {}) =>
      this.request<StartWorkersData, any>({
        path: `/api/workers/start`,
        method: "POST",
        ...params,
      }),

    /**
     * No description
     *
     * @name UpdateWorker
     * @summary Update Worker
     * @request PUT:/api/workers/{worker_id}
     */
    updateWorker: (
      workerId: number,
      data: WorkerInput,
      params: RequestParams = {},
    ) =>
      this.request<UpdateWorkerData, HTTPValidationError>({
        path: `/api/workers/${workerId}`,
        method: "PUT",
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
     * @description Let a worker finish its current file, and give it no new ones.
     *
     * @name PauseWorker
     * @summary Pause Worker
     * @request POST:/api/workers/{worker_id}/pause
     */
    pauseWorker: (workerId: number, params: RequestParams = {}) =>
      this.request<PauseWorkerData, HTTPValidationError>({
        path: `/api/workers/${workerId}/pause`,
        method: "POST",
        ...params,
      }),

    /**
     * No description
     *
     * @name ResumeWorker
     * @summary Resume Worker
     * @request POST:/api/workers/{worker_id}/resume
     */
    resumeWorker: (workerId: number, params: RequestParams = {}) =>
      this.request<ResumeWorkerData, HTTPValidationError>({
        path: `/api/workers/${workerId}/resume`,
        method: "POST",
        ...params,
      }),
  };
}
