import React from 'react';
import {TemplateId} from '../types';
import {
  ComparisonSplitTemplate,
  MetricDashboardTemplate,
  SummaryTakeawaysTemplate,
  TitleHeroTemplate,
} from './BasicTemplates';
import {
  ArchitectureFlowTemplate,
  CodeWalkthroughTemplate,
  TimelineSequenceTemplate,
} from './FlowAndCodeTemplates';
import {DataChartTemplate, FormulaDerivationTemplate} from './MathAndChartTemplates';
import {TemplateComponentProps} from './shared';

export type {TemplateComponentProps} from './shared';
export {
  TitleHeroTemplate,
  ComparisonSplitTemplate,
  MetricDashboardTemplate,
  SummaryTakeawaysTemplate,
} from './BasicTemplates';
export {
  ArchitectureFlowTemplate,
  CodeWalkthroughTemplate,
  TimelineSequenceTemplate,
} from './FlowAndCodeTemplates';
export {FormulaDerivationTemplate, DataChartTemplate, computeChartScale} from './MathAndChartTemplates';

export const TEMPLATE_REGISTRY: Record<Exclude<TemplateId, 'custom'>, React.FC<TemplateComponentProps>> = {
  'title-hero': TitleHeroTemplate,
  'architecture-flow': ArchitectureFlowTemplate,
  'code-walkthrough': CodeWalkthroughTemplate,
  'comparison-split': ComparisonSplitTemplate,
  'timeline-sequence': TimelineSequenceTemplate,
  'metric-dashboard': MetricDashboardTemplate,
  'summary-takeaways': SummaryTakeawaysTemplate,
  'formula-derivation': FormulaDerivationTemplate,
  'data-chart': DataChartTemplate,
};

export function renderTemplate(
  templateId: Exclude<TemplateId, 'custom'> | undefined,
  props: TemplateComponentProps,
): React.ReactElement {
  const Component = (templateId && TEMPLATE_REGISTRY[templateId]) || TEMPLATE_REGISTRY['title-hero'];
  return <Component {...props} />;
}
