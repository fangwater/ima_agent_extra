"""Optional literal chart identity extension. Unknown semantics remain null."""
import copy

def _object(**properties):
    return {'type':'object','properties':properties,'required':list(properties),'additionalProperties':False}
STRING={'type':'string'}
NULLABLE_STRING={'type':['string','null']}
IDS={'type':'array','items':STRING}

def extend_analysis_schema(schema):
    chart=schema['properties']['charts']['items']
    series=_object(**{key:copy.deepcopy(NULLABLE_STRING) for key in ('label','raw_label','subject','metric_code','unit','frequency','method','scope')},evidence_ids=copy.deepcopy(IDS))
    identity=_object(**{key:copy.deepcopy(STRING) for key in ('publisher','dataset','subject','metric_code','unit','scope','frequency','method')},legends=copy.deepcopy(IDS))
    additions={key:copy.deepcopy(NULLABLE_STRING) for key in ('institution','source','publisher','dataset','raw_source')}
    additions.update(identity_evidence_ids=copy.deepcopy(IDS),identity_notes=copy.deepcopy(IDS),mapping_identity={'anyOf':[identity,{'type':'null'}]})
    chart['properties'].update(additions);chart['required'].extend(additions)
    chart['properties']['series']={'type':'array','items':series}
    return schema

def extend_review_schema(schema):
    fields=_object(chart_id=STRING,decision={'type':'string','enum':['verified','review_required']},evidence_ids=IDS,notes=STRING)
    schema['properties']['chart_identity_decisions']={'type':'array','items':fields};schema['required'].append('chart_identity_decisions')
    return schema
