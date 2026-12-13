"use client";

import type { DataUIPart } from "ai";
import type React from "react";
import { createContext, useCallback, useContext, useMemo, useState } from "react";
import type { CustomUIDataTypes, WaitingStatusData } from "@/lib/types";

type DataStreamContextValue = {
  dataStream: DataUIPart<CustomUIDataTypes>[];
  setDataStream: React.Dispatch<
    React.SetStateAction<DataUIPart<CustomUIDataTypes>[]>
  >;
  /**
   * Progress for the plain chat turn (model thinking, health notices). Only
   * ever one of these per chat, so a single slot is correct here.
   */
  waitingStatus: WaitingStatusData | undefined;
  setWaitingStatus: React.Dispatch<
    React.SetStateAction<WaitingStatusData | undefined>
  >;
  /**
   * Live progress for each running Agent Framework delegation, keyed by tool-
   * call id. Keyed rather than one shared slot: several agents can be
   * delegated at once, and on a single global line they overwrite each other,
   * so N concurrent agents look like one agent that rarely speaks.
   */
  delegationStatuses: Record<string, WaitingStatusData>;
  recordDelegationStatus: (status: WaitingStatusData) => void;
  setDelegationStatuses: React.Dispatch<
    React.SetStateAction<Record<string, WaitingStatusData>>
  >;
  clearDelegationStatuses: () => void;
};

const DataStreamContext = createContext<DataStreamContextValue | null>(null);

export function DataStreamProvider({
  children,
}: {
  children: React.ReactNode;
}) {
  const [dataStream, setDataStream] = useState<DataUIPart<CustomUIDataTypes>[]>(
    []
  );
  const [waitingStatus, setWaitingStatus] = useState<WaitingStatusData>();
  const [delegationStatuses, setDelegationStatuses] = useState<
    Record<string, WaitingStatusData>
  >({});

  const recordDelegationStatus = useCallback((status: WaitingStatusData) => {
    // A status with no identity cannot be routed to a specific card; the
    // plain-chat slot is the only sensible place for it.
    if (!status.delegationId) {
      setWaitingStatus(status);
      return;
    }
    setDelegationStatuses((current) => ({
      ...current,
      [status.delegationId as string]: status,
    }));
  }, []);

  const clearDelegationStatuses = useCallback(() => {
    setDelegationStatuses({});
  }, []);

  const value = useMemo(
    () => ({
      clearDelegationStatuses,
      dataStream,
      delegationStatuses,
      recordDelegationStatus,
      setDelegationStatuses,
      setDataStream,
      setWaitingStatus,
      waitingStatus,
    }),
    [
      clearDelegationStatuses,
      dataStream,
      delegationStatuses,
      recordDelegationStatus,
      waitingStatus,
    ]
  );

  return (
    <DataStreamContext.Provider value={value}>
      {children}
    </DataStreamContext.Provider>
  );
}

export function useDataStream() {
  const context = useContext(DataStreamContext);
  if (!context) {
    throw new Error("useDataStream must be used within a DataStreamProvider");
  }
  return context;
}
