"""Publish the industry model and its inputs into sh_dev fundamentals."""
import argparse
import json

from psycopg.types.json import Jsonb

from .fundamental_research import load_table, research_connection
from .fundamental_research_inputs import identity
from .industry_prediction import REGISTRY, DERIVED_REGISTRY, series_definitions
from .paths import ROOT, local_path, read_json, sha256

SCHEMA = ROOT / 'db/sh_dev_industry_model_v1.sql'


def publish(run, apply):
    summary, inputs, preds = (read_json(run / filename) for filename in
                              ('summary.json', 'inputs.json', 'predictions.json'))
    run_id, parameters = summary['run_id'], summary['parameters']
    if (identity(parameters) != run_id or identity(inputs) != parameters['inputs']
            or sha256(REGISTRY) != parameters['registry'] or sha256(DERIVED_REGISTRY) != parameters['formulas']
            or identity({'metrics': summary['metrics'], 'predictions': preds}) != summary['result_sha256']):
        raise ValueError('Industry model bundle checksum mismatch')
    specs = series_definitions()
    signals, links = [], []
    for row in preds:
        key = {name: row[name] for name in ('commodity', 'signal_date')}
        signals.append({'run_id': run_id, **row, 'realized_return': row['target_return'],
                        'industry_prediction': row['prediction']['industry_ridge'],
                        'integrated_prediction': row['prediction']['integrated_ridge'], 'payload': Jsonb(row)})
        for feature in row['trained_industry_features']:
            links.extend({'run_id': run_id, **key, 'factor': feature, 'input_id': ident}
                         for ident in set(row['industry_inputs'][feature]['input_ids']))
    planned = [
        ('industry_model_run', ('run_id', 'payload'), ('run_id',), [
            {'run_id': run_id, 'payload': Jsonb({**summary, 'formulas': read_json(DERIVED_REGISTRY)})}]),
        ('industry_model_series', ('run_id', 'code', 'product', 'block', 'unit', 'payload'), ('run_id', 'code'), [
            {'run_id': run_id, **spec, 'payload': Jsonb(spec)} for spec in specs.values()]),
        ('industry_model_observation', ('run_id', 'input_id', 'series_code', 'period_start', 'period_end',
                                       'available_at', 'value', 'value_basis', 'payload'), ('run_id', 'input_id'), [
            {'run_id': run_id, **row, 'payload': Jsonb(row)} for row in inputs]),
        ('industry_model_signal', ('run_id', 'commodity', 'signal_date', 'contract', 'industry_prediction',
                                  'integrated_prediction', 'realized_return', 'train_last_known_date', 'payload'),
         ('run_id', 'commodity', 'signal_date'), signals),
        ('industry_model_signal_input', ('run_id', 'commodity', 'signal_date', 'factor', 'input_id'),
         ('run_id', 'commodity', 'signal_date', 'factor', 'input_id'), links),
    ]
    with research_connection('industry_model_v1') as connection:
        connection.execute("SELECT pg_advisory_xact_lock(hashtext('fundamentals.industry-model-v1'))")
        connection.execute(SCHEMA.read_text())
        tables = {name: load_table(connection, name, columns, key, rows) for name, columns, key, rows in planned}
        if not apply:
            connection.rollback()
    return {'run_id': run_id, 'applied': apply, 'tables': tables}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('folder')
    parser.add_argument('--apply', action='store_true')
    args = parser.parse_args()
    folder = local_path(args.folder, must_exist=False)
    run = local_path(read_json(folder / 'latest-run.json')['directory'], must_exist=False)
    if run.parent != folder / 'runs':
        raise ValueError('Industry run directory leaves its bundle')
    print(json.dumps(publish(run, args.apply), ensure_ascii=False, indent=2))
