"""Build a reproducible commodity research bundle and publish it over SSH."""
import argparse
from contextlib import contextmanager
import csv
from datetime import date
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory

from .analyst_factor import VERSION as ANALYST_VERSION, run_analyst, screen
from .fundamental_backtest import MODELS, VERSION, build_samples, evaluate, walk_forward
from .fundamental_research_inputs import FACTOR_BLOCKS, PRODUCTS, build_graph, checked_source, identity, load_market, refresh_recent
from .paths import ROOT, local_path, read_json, sha256, write_json
from .storage import AnalysisStore

SCHEMAS = tuple(ROOT / 'db' / f'sh_dev_fundamental_research_v{version}.sql' for version in (1, 2, 3))
DEFAULT_MODEL = ROOT / 'fundamentals/industry_model.json'


def persist(path, value):
    if path.exists():
        if read_json(path) != value:
            raise ValueError(f'Artifact already exists with other contents: {path.name}')
    else:
        write_json(path, value)


def prepare(folder, through, shfe=None):
    with AnalysisStore().session() as connection:
        connection.execute('SET TRANSACTION READ ONLY')
        graph = build_graph(connection, read_json(DEFAULT_MODEL))
        quotes, stock = load_market(connection)
    persist(folder / 'report-graph.json', graph)
    receipt = None
    if through is not None:
        latest_quotes, latest_stock, receipt = refresh_recent(folder / 'exchange-requests', through, quotes, stock)
        quotes.extend(latest_quotes)
        stock.extend(latest_stock)
    supplements = {}
    if shfe:
        quotes_path, warehouse_path = map(local_path, shfe)
        quote_bundle, warehouse_bundle = map(read_json, (quotes_path, warehouse_path))
        if quote_bundle['gaps'] or (quote_bundle['first'], quote_bundle['last'], quote_bundle['sessions']) != (
                warehouse_bundle['first'], warehouse_bundle['last'], warehouse_bundle['sessions']):
            raise ValueError('Incomplete SHFE contract calendar or incompatible warehouse input')
        quotes.extend(quote_bundle['quotes'])
        stock.extend(warehouse_bundle['warehouse'])
        checked = {}
        sources = [*quote_bundle['quotes'], *(row['sources'][0] for row in warehouse_bundle['warehouse'])]
        for row in sources:
            checked_source(row['raw_path'], row['source_sha256'], checked)
        for name, path, bundle in (('quotes', quotes_path, quote_bundle), ('warehouse', warehouse_path, warehouse_bundle)):
            supplements[name] = {key: value for key, value in bundle.items() if key != name} | {
                'manifest_path': str(path.relative_to(ROOT)), 'sha256': sha256(path)}
    persist(folder / 'official-inputs.json', {'quotes': quotes, 'warehouse': stock, 'refresh': receipt,
                                             'shfe_archive': supplements})
    return {'graph': graph['coverage'], 'nodes': len(graph['nodes']), 'edges': len(graph['edges']),
            'quotes': len(quotes), 'warehouse': len(stock), 'refresh': receipt, 'shfe_archive': supplements}


def csv_export(path, rows):
    if not rows:
        return
    with path.open('w', newline='', encoding='utf-8') as output:
        writer = csv.DictWriter(output, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)


def backtest(folder, horizon, min_train, penalty):
    inputs = read_json(folder / 'official-inputs.json')
    graph_path = folder / 'report-graph.json'
    input_sha = sha256(folder / 'official-inputs.json')
    graph_sha = sha256(graph_path)
    graph = read_json(graph_path)
    if graph.get('version') != 'report-industry-graph-v2':
        raise ValueError('Prepare a report-industry-graph-v2 bundle before running this backtest')
    screens = screen(graph)
    parameters = {
        'version': VERSION, 'horizon': horizon, 'min_train': min_train, 'ridge_penalty': penalty,
        'availability': 'historical reconstruction from archived official GFEX and SHFE snapshots',
        'availability_rules': {'market_quotes': 'signal after trading-day close, entry next session open',
                               'shfe_market': 'only snapshots updated before 21:00 on the signal day',
                               'shfe_training_labels': 'opening-price source update dates also precede the training cutoff',
                               'warehouse': 'lags of 1 and 6 actual exchange sessions'},
        'feature_columns': list(FACTOR_BLOCKS)[:3],
        'industry_factor_binding': FACTOR_BLOCKS,
        'portfolio': 'one unit-notional long/short exposure, no overlapping holding periods per model',
        'models': list(MODELS),
        'round_trip_cost_bps': [5, 10, 20],
        'analyst_factor_policy': {'version': ANALYST_VERSION,
                                  'available_at': 'later of verified local digest commit and independent review',
                                  'cutoff': 'strictly before 15:00 Asia/Shanghai on the signal date',
                                  'comparison': 'paired warehouse ridge and analyst ridge on analyst-eligible dates'},
        'implementation': sha256(Path(__file__).with_name('fundamental_backtest.py')),
        'analyst_implementation': sha256(Path(__file__).with_name('analyst_factor.py')),
    }
    result, all_predictions, all_trades = {}, [], []
    analyst = {'screens': screens, 'observations': {}, 'predictions': {}}
    for variety in [code for code in PRODUCTS if any(row['commodity'] == code for row in inputs['quotes'])]:
        quotes = [row for row in inputs['quotes'] if row['commodity'] == variety]
        receipts = [row for row in inputs['warehouse'] if row['commodity'] == variety]
        samples, exclusions = build_samples(quotes, receipts, horizon=horizon)
        predictions = walk_forward(samples, min_train=min_train, penalty=penalty)
        stats, trades = evaluate(predictions)
        analyst_stats, observations, analyst_predictions = run_analyst(samples, screens, min_train=min_train,
                                                                         penalty=penalty)
        analyst['observations'][variety] = observations
        analyst['predictions'][variety] = analyst_predictions
        if not stats['realized_predictions']:
            raise ValueError(f'Insufficient realized test observations for {variety}')
        result[variety] = {**stats, 'contract_days': len(quotes), 'warehouse_dates': len(receipts),
            'quote_first': min(row['trade_date'] for row in quotes),
            'quote_last': max(row['trade_date'] for row in quotes),
            'warehouse_first': min(row['trade_date'] for row in receipts),
            'warehouse_last': max(row['trade_date'] for row in receipts),
            'warehouse_unit': '手' if variety in ('si', 'ps') else '吨',
            'sample_exclusions': exclusions,
            'analyst': analyst_stats,
        }
        all_predictions.extend({'commodity': variety, **row} for row in predictions)
        all_trades.extend({'commodity': variety, **row} for row in trades)
    run_id = identity({'parameters': parameters, 'input_sha256': input_sha, 'graph_sha256': graph_sha})
    output = folder / 'runs' / run_id
    summary = {'run_id': run_id, 'model_version': VERSION, 'input_sha256': input_sha, 'graph_sha256': graph_sha,
               'parameters': parameters, 'metrics': result,
               'result_sha256': identity({'metrics': result, 'predictions': all_predictions, 'analyst': analyst,
                                          'trades': all_trades})}
    persist(output / 'summary.json', summary)
    persist(output / 'predictions.json', all_predictions)
    persist(output / 'analyst-factor.json', analyst)
    csv_export(output / 'trades.csv', all_trades)
    write_json(folder / 'latest-run.json', {'directory': str(output.relative_to(ROOT)), 'run_id': run_id})
    return summary


def load_table(connection, name, columns, keys, rows):
    from psycopg import sql

    table = sql.Identifier('fundamentals', name)
    stage = sql.Identifier('stage_' + name)
    fields = sql.SQL(', ').join(map(sql.Identifier, columns))
    connection.execute(sql.SQL('CREATE TEMP TABLE {} ON COMMIT DROP AS SELECT {} FROM {} WITH NO DATA')
                       .format(stage, fields, table))
    key_fields = sql.SQL(', ').join(map(sql.Identifier, keys))
    connection.execute(sql.SQL('ALTER TABLE {} ADD PRIMARY KEY ({})').format(stage, key_fields))
    with connection.cursor() as cursor:
        with cursor.copy(sql.SQL('COPY {} ({}) FROM STDIN').format(stage, fields)) as copy:
            for row in rows:
                copy.write_row([row[column] for column in columns])
    inserted = connection.execute(sql.SQL('INSERT INTO {} ({}) SELECT {} FROM {} WHERE TRUE ON CONFLICT DO NOTHING')
                                  .format(table, fields, fields, stage)).rowcount
    match = sql.SQL(' AND ').join(
        sql.SQL('t.{} IS NOT DISTINCT FROM s.{}').format(sql.Identifier(column), sql.Identifier(column))
        for column in columns
    )
    present = connection.execute(
        sql.SQL('SELECT count(*) FROM {} s JOIN {} t USING ({}) WHERE {}')
        .format(stage, table, key_fields, match)
    ).fetchone()[0]
    if present != len(rows):
        raise ValueError(f'Conflicting or missing persisted rows in {name}')
    return {'input_rows': len(rows), 'inserted': inserted, 'verified': present}


def prediction_inputs(run_id, predictions):
    groups = {
        'same_contract_close': ('momentum_start', 'momentum_end'),
        'near_far_close': ('near_close', 'far_close'),
        'warehouse_quantity': ('warehouse_start', 'warehouse_end'),
    }
    for row in predictions:
        key = {'run_id': run_id, 'commodity': row['commodity'], 'signal_date': row['signal_date']}
        for feature, roles in groups.items():
            is_warehouse = feature == 'warehouse_quantity'
            ids = row['feature_inputs'].get(feature)
            if ids is None and is_warehouse:
                ids = row['feature_inputs']['warehouse_lots']
            for role, ident in zip(roles, ids, strict=True):
                yield {**key, 'input_role': role, 'quote_id': None if is_warehouse else ident,
                       'warehouse_id': ident if is_warehouse else None}
        if row['target_return'] is not None:
            for role, ident in zip(('entry_open', 'exit_open'), row['execution_inputs'], strict=True):
                yield {**key, 'input_role': role, 'quote_id': ident, 'warehouse_id': None}


def write_bundle(connection, summary, graph, inputs, predictions, trades, analyst):
    from psycopg.types.json import Jsonb

    for schema in SCHEMAS:
        connection.execute(schema.read_text())
    run_id = summary['run_id']
    planned = [
        ('research_run', ('run_id', 'model_version', 'input_sha256', 'graph_sha256', 'parameters', 'metrics'),
         ('run_id',), [{**summary, 'parameters': Jsonb(summary['parameters']), 'metrics': Jsonb(summary['metrics'])}]),
        ('graph_node', ('run_id', 'node_id', 'kind', 'label', 'payload'), ('run_id', 'node_id'),
         [{'run_id': run_id, **row, 'payload': Jsonb(row['payload'])} for row in graph['nodes']]),
        ('graph_edge', ('run_id', 'edge_id', 'origin', 'target', 'relation', 'layer', 'payload'), ('run_id', 'edge_id'),
         [{'run_id': run_id, **row, 'payload': Jsonb(row['payload'])} for row in graph['edges']]),
        ('exchange_contract_quote', ('input_id', 'commodity', 'trade_date', 'contract', 'open_price',
            'close_price', 'settlement_price', 'volume', 'open_interest', 'unit', 'source_url', 'raw_path',
            'source_sha256', 'retrieved_at', 'market_updated_at'), ('input_id',),
         [{'market_updated_at': None, **row, 'unit': '元/吨'} for row in inputs['quotes']]),
        ('exchange_warehouse_receipt', ('input_id', 'commodity', 'trade_date', 'lots', 'tonnes', 'sources'),
         ('input_id',), [{'lots': None, 'tonnes': None, **row, 'sources': Jsonb(row['sources'])}
                          for row in inputs['warehouse']]),
        ('factor_prediction', ('run_id', 'commodity', 'signal_date', 'contract', 'entry_date', 'exit_date',
            'train_last_exit', 'market_prediction', 'warehouse_prediction', 'realized_return', 'payload'),
         ('run_id', 'commodity', 'signal_date'), [
             {'run_id': run_id, **row, 'market_prediction': row['prediction']['market_ridge'],
              'warehouse_prediction': row['prediction']['warehouse_ridge'],
              'realized_return': row['target_return'], 'payload': Jsonb(row)} for row in predictions
         ]),
        ('factor_prediction_input', ('run_id', 'commodity', 'signal_date', 'input_role', 'quote_id', 'warehouse_id'),
         ('run_id', 'commodity', 'signal_date', 'input_role'), list(prediction_inputs(run_id, predictions))),
        ('backtest_trade', ('run_id', 'commodity', 'signal_date', 'model', 'contract', 'entry_date', 'exit_date',
                           'position', 'gross_return', 'return_10bp'),
         ('run_id', 'commodity', 'signal_date', 'model'), [{'run_id': run_id, **row} for row in trades]),
        ('analyst_factor_screen', ('run_id', 'assertion_id', 'report_id', 'status', 'payload'),
         ('run_id', 'assertion_id'), [{'run_id': run_id, **row, 'payload': Jsonb(row),
            'status': 'pending' if row['reasons'] else 'eligible'} for row in analyst['screens']]),
        ('analyst_factor_observation', ('run_id', 'commodity', 'signal_date', 'contract', 'value', 'payload'),
         ('run_id', 'commodity', 'signal_date'), [
             {'run_id': run_id, 'commodity': commodity, **row, 'payload': Jsonb(row)}
             for commodity, rows in analyst['observations'].items() for row in rows]),
    ]
    return {name: load_table(connection, name, columns, keys, rows)
            for name, columns, keys, rows in planned}


@contextmanager
def research_connection(application_name):
    import psycopg

    with TemporaryDirectory(dir=ROOT / 'tmp', prefix='fpg.') as local:
        control = str(Path(local) / 'ssh')
        forwarded = str(Path(local) / '.s.PGSQL.5435') + ':/var/run/postgresql/.s.PGSQL.5435'
        subprocess.run(['ssh', '-M', '-S', control, '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=10',
                        '-o', 'ExitOnForwardFailure=yes', '-fNT', '-L', forwarded, 'sh_dev'],
                       check=True, timeout=18)
        try:
            with psycopg.connect(host=local, port=5435, user='fundamentals_owner', dbname='fundamentals',
                                 connect_timeout=5, application_name=application_name) as connection:
                target = connection.execute(
                    "SELECT current_database(), current_user, current_schema(), inet_server_addr() IS NULL"
                ).fetchone()
                if target != ('fundamentals', 'fundamentals_owner', 'fundamentals', True):
                    raise ValueError('Unexpected remote fundamentals database')
                yield connection
        finally:
            subprocess.run(['ssh', '-S', control, '-O', 'exit', 'sh_dev'], capture_output=True, timeout=6)


def publish(folder, run, *, apply=False):
    summary = read_json(run / 'summary.json')
    inputs_path, graph_path = folder / 'official-inputs.json', folder / 'report-graph.json'
    if sha256(inputs_path) != summary['input_sha256'] or sha256(graph_path) != summary['graph_sha256']:
        raise ValueError('Official inputs or graph no longer match the backtest')
    if summary['run_id'] != identity({key: summary[key] for key in ('parameters', 'input_sha256', 'graph_sha256')}):
        raise ValueError('Backtest run identity mismatch')
    inputs, graph = read_json(inputs_path), read_json(graph_path)
    predictions = read_json(run / 'predictions.json')
    trades = []
    for variety in summary['metrics']:
        _, variety_trades = evaluate([row for row in predictions if row['commodity'] == variety])
        trades.extend({'commodity': variety, **row} for row in variety_trades)
    result = {'metrics': summary['metrics'], 'predictions': predictions}
    analyst = {'screens': [], 'observations': {}}
    if 'analyst_factor_policy' in summary['parameters']:
        analyst = read_json(run / 'analyst-factor.json')
        result.update(analyst=analyst, trades=trades)
    if identity(result) != summary['result_sha256']:
        raise ValueError('Backtest metrics or predictions no longer match the saved result')
    with research_connection('fundamental_research_v1') as connection:
        connection.execute("SELECT pg_advisory_xact_lock(hashtext('fundamentals.research-v1'))")
        counts = write_bundle(connection, summary, graph, inputs, predictions, trades, analyst)
        if not apply:
            connection.rollback()
    return {'run_id': summary['run_id'], 'target': 'sh_dev/fundamentals', 'applied': apply, 'tables': counts}


def main():
    import json

    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='action', required=True)
    preparation = commands.add_parser('prepare')
    preparation.add_argument('folder')
    preparation.add_argument('--through', type=date.fromisoformat)
    preparation.add_argument('--shfe', nargs=2, metavar=('CONTRACT_QUOTE_ARCHIVE', 'WAREHOUSE_ARCHIVE'))
    trial = commands.add_parser('backtest')
    trial.add_argument('folder')
    trial.add_argument('--horizon', type=int, default=5)
    trial.add_argument('--min-train', type=int, default=120)
    trial.add_argument('--penalty', type=float, default=10)
    upload = commands.add_parser('publish')
    upload.add_argument('folder')
    upload.add_argument('--apply', action='store_true')
    args = parser.parse_args()
    folder = local_path(args.folder, must_exist=False)
    if args.action == 'prepare':
        result = prepare(folder, args.through, args.shfe)
    elif args.action == 'backtest':
        result = backtest(folder, args.horizon, args.min_train, args.penalty)
    else:
        run = local_path(read_json(folder / 'latest-run.json')['directory'], must_exist=False)
        if run.parent != folder / 'runs':
            raise ValueError('Backtest directory is outside this bundle')
        result = publish(folder, run, apply=args.apply)
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
