import type * as React from 'react';
export interface EditorialRun {
  id: string;
  revision: number;
  limit: string;
  can_reuse?: boolean;
  landmark?: boolean;
  layout?: {observation:string};
  retake?: {position:number; detail:string; review_url?:string};
}
export function createEditorialRecovery(react: typeof React): React.ComponentType<{run:EditorialRun; csrfToken:string}>;
