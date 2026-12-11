import { useI18n } from "@/i18n/hooks/useI18n";
import React from "react";
import { WorkflowsPage } from "./workflows.page";
import { FacetDto } from "@/features/filter";
import { createServerApiClient } from "@/shared/api/server";
import { getInitialFacets } from "@/features/filter/api";

export default async function Page() {
  let initialFacets: FacetDto[] | null = null;

  try {
    const api = await createServerApiClient();
    initialFacets = await getInitialFacets(api, "workflows");
  } catch (error) {
    console.log(error);
  }
  return (
    <WorkflowsPage
      initialFacetsData={
        initialFacets
          ? { facets: initialFacets, facetOptions: null }
          : undefined
      }
    />
  );
}

export const metadata = {
  title: "更夫 - 工作流",
  description: "用更夫自动化你的工作流。",
};
