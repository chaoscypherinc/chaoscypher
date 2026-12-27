// Copyright (C) 2024-2026 Chaos Cypher, Inc.
// SPDX-License-Identifier: AGPL-3.0-only

import { apiClient } from './client';

export interface BackupInfo {
  database: string;
  filename: string;
  size: number;
  created_at: string;
  /** Made by the schedule, which deletes its own old backups and no others. */
  scheduled: boolean;
}

export interface RestoreResult {
  database: string;
  restored_from: string;
  safety_copy: string | null;
}

/** A backup named with its database: filenames alone repeat across databases. */
export type BackupRef = Pick<BackupInfo, 'database' | 'filename'>;

export const backupApi = {
  create: async (): Promise<BackupInfo> => {
    const response = await apiClient.post<BackupInfo>('/backup');
    return response.data;
  },

  list: async (): Promise<BackupInfo[]> => {
    const response = await apiClient.get<{ backups: BackupInfo[] }>('/backup');
    return response.data.backups;
  },

  restore: async ({ database, filename }: BackupRef): Promise<RestoreResult> => {
    const response = await apiClient.post<RestoreResult>(`/backup/${filename}/restore`, undefined, {
      params: { database },
    });
    return response.data;
  },

  download: async ({ database, filename }: BackupRef): Promise<void> => {
    const response = await apiClient.get(`/backup/${filename}/download`, {
      params: { database },
      responseType: 'blob',
    });
    const url = window.URL.createObjectURL(response.data as Blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = filename;
    document.body.appendChild(a);
    a.click();
    window.URL.revokeObjectURL(url);
    document.body.removeChild(a);
  },

  delete: async ({ database, filename }: BackupRef): Promise<void> => {
    await apiClient.delete(`/backup/${filename}`, { params: { database } });
  },
};
