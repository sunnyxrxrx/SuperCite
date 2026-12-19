"""Catalog and offline CLI for the complete evaluation suite."""
import argparse
import json
from pathlib import Path
from .metric_registry import VERSION
from .extended_metrics import overall_score
from .judge_aggregation import aggregate_cases


CATALOG = {
    'retrieval': (
        'scholar_identity_accuracy','representative_precision_at_k','paper_identity_accuracy',
        'citation_precision','reference_set_recall','citation_f1','unique_citing_papers',
        'research_direction_coverage'),
    'fulltext': (
        'full_text_acquisition_rate','parse_success_rate','citation_localization_rate',
        'review_coverage','representative_coverage','failure_recovery_rate'),
    'evidence': (
        'citation_edge_accuracy','quote_authenticity_rate','quote_verification_coverage',
        'strict_verified_quote_rate','evidence_entailment_rate','claim_support_rate',
        'unsupported_claim_rate','confirmed_fabrication_rate','unverifiable_evidence_rate'),
    'impact': (
        'verified_method_adoption_count','verified_method_extension_count','verified_positive_evaluation_count',
        'method_adoption_precision','method_adoption_recall','method_extension_precision',
        'method_extension_recall','positive_evaluation_precision','positive_evaluation_recall',
        'citation_type_macro_f1','relation_method_adoption_precision','relation_method_adoption_recall',
        'relation_method_extension_precision','relation_method_extension_recall',
        'relation_positive_evaluation_precision','relation_positive_evaluation_recall',
        'relation_citation_type_macro_f1','substantive_evidence_precision','substantive_evidence_yield'),
    'efficiency': (
        'wall_time_seconds','input_tokens','output_tokens','llm_requests','tool_calls',
        'network_requests','transferred_bytes','pdf_downloads','actual_cost_usd','cache_hit_rate',
        'verified_evidence_per_minute','verified_evidence_per_dollar'),
    'robustness': ('task_success_rate','task_completion_rate','submission_success_rate','timeout_rate','failure_recovery_rate',
                   'appropriate_abstention_rate','budget_compliance'),
    'judge': ('dimension_scores','total_score','winner','confidence','position_consistency',
              'position_bias','win_rate','tie_rate','inconsistency','valid_judgment_coverage',
              'inter_judge_agreement','nominal_krippendorff_alpha'),
    'calibration': ('mae','spearman','winner_agreement','wrong_citation_agreement',
                    'wrong_citation_precision','wrong_citation_recall','fabrication_agreement',
                    'fabrication_precision','fabrication_recall','background_vs_substantive_agreement'),
    'repeated_runs': ('sample_variance','sample_sd','mean','minimum','maximum','missing_run_ids'),
    'optional_composite': ('optional_quality','overall_score'),
}


def catalog():
    return dict(metric_version=VERSION, groups=CATALOG,
        impact_matrix='impact_matrix.<frozen research direction>.<citation type>',
        rules=dict(missing='null with missing_reason, never imputed zero',
            objective='independent evidence/metadata/human labels; never replaced with LLM scores',
            recall='finite reference set only; relation_* requires complete candidate labels',
            classification='unprefixed impact metrics score submitted evidence units; relation_* scores candidate pairs',
            direction='coverage requires human-supported evidence and independent direction labels',
            repeated_runs='same task/mode/system/cache/protocol/metric version only',
            composite='explicit optional 60/40; all six objective components required',
            robustness='submission_success_rate is mechanical; task_success_rate also requires frozen independent completion checks',
            cost='actual bill telemetry required; estimated cost remains separate',
            model_confidence='self-reported confidence, not calibrated probability'))


def combine_results(objective, judge, enabled=False):
    hashes = {k.replace('\\','/'):v for k,v in objective.get('inputs',{}).items()}
    report_hash = hashes.get('normalized/report.md')
    if not report_hash or report_hash != judge.get('source_report_sha256'):
        raise ValueError('objective and judge must bind to the same original report')
    if not objective.get('task_sha256') or objective['task_sha256'] != judge.get('task_sha256'):
        raise ValueError('objective and judge must bind to the same public task')
    score = judge['pointwise']['total_score']['mean']
    return dict(metric_version=VERSION, objective=objective, llm_judge=judge,
        overall_score=overall_score(objective['metrics'],score,enabled),
        warning='Independent objective checks, model judgments and human calibration are distinct.')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='command', required=True)
    cat = commands.add_parser('catalog')
    cat.add_argument('output', type=Path)
    combine = commands.add_parser('combine')
    combine.add_argument('objective', type=Path)
    combine.add_argument('pointwise', type=Path, help='single_report pointwise_results.json')
    combine.add_argument('output', type=Path)
    combine.add_argument('--enable-experimental-composite', action='store_true')
    pairs = commands.add_parser('aggregate-pairs')
    pairs.add_argument('packet', type=Path, help='private JSON with votes, participant_families, identities')
    pairs.add_argument('output', type=Path)
    args = parser.parse_args()
    if args.command == 'catalog':
        result = catalog()
    elif args.command == 'aggregate-pairs':
        packet = json.loads(args.packet.read_bytes())
        result = aggregate_cases(packet['votes'],packet['participant_families'],packet['identities'])
    else:
        objective = json.loads(args.objective.read_bytes())
        judge = json.loads(args.pointwise.read_bytes())
        result = combine_results(objective,judge,args.enable_experimental_composite)
    with args.output.open('x', encoding='utf8') as f:
        json.dump(result,f,ensure_ascii=False,indent=2,allow_nan=False)


if __name__ == '__main__':
    main()
