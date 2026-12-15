"""Deploy only the reviewed Radar assessment endpoint after explicit approval."""
import argparse,base64,datetime,hashlib,json,os,time
from pathlib import Path
import boto3
from botocore.exceptions import ClientError

REGION='us-east-1'
# Require an explicit target account; never embed a student's account in public source.
ACCOUNT=os.getenv('RADAR_AWS_ACCOUNT_ID', '')
NAME='open-source-radar-demo'
TABLE='open-source-radar'
ROLE=f'arn:aws:iam::{ACCOUNT}:role/LabRole'
EXPIRES='2026-12-29T04:59:59Z'
VERSION='f0e1a197da14499481dc4da2f7c879f3'
TAGS={'Project':'open-source-radar','Purpose':'assessment-demo'}

def save(state,path):
    path.write_text(json.dumps(state,indent=2,default=str)+'\n')

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--bundle',type=Path,required=True)
    parser.add_argument('--state',type=Path,default=Path('serverless-deployment.json'))
    parser.add_argument('--apply',action='store_true')
    args=parser.parse_args()
    if len(ACCOUNT) != 12 or not ACCOUNT.isdigit():
        parser.error('Set RADAR_AWS_ACCOUNT_ID to the intended 12-digit AWS account before planning or applying')
    blob=args.bundle.read_bytes()
    expected_sha=hashlib.sha256(blob).hexdigest()
    plan={'function':NAME,'region':REGION,'role':ROLE,'table':TABLE,'memory_mb':512,'timeout_seconds':10,'reserved_concurrency':2,'http_api_rate_per_second':2,'http_api_burst':10,'expires_at':EXPIRES,'bundle_sha256':expected_sha,'ec2_schedule':'unchanged','refresh':'disabled; serve existing published snapshot','public_routes':'HTTP API default route to read-only adapter'}
    # The default command renders the plan without making AWS calls.
    if not args.apply:
        print(json.dumps(plan,indent=2));return
    session=boto3.Session(region_name=REGION)
    assert session.client('sts').get_caller_identity()['Account']==ACCOUNT,'Wrong AWS account'
    ddb=session.client('dynamodb')
    pointer=ddb.get_item(TableName=TABLE,Key={'pk':{'S':'control'},'sk':{'S':'active'}},ConsistentRead=True)['Item']
    assert pointer['version']['S']==VERSION,'Published version changed; review before deploying'
    lam=session.client('lambda'); api=session.client('apigatewayv2'); logs=session.client('logs')
    # Use the same receipt to resume a partial deployment.
    state=json.loads(args.state.read_text()) if args.state.exists() else {'plan':plan,'created_at':datetime.datetime.now(datetime.timezone.utc).isoformat()}
    assert state['plan']==plan,'Plan changed; inspect partial deployment first'
    try:
        current=lam.get_function(FunctionName=NAME)
        assert state.get('function_arn')==current['Configuration']['FunctionArn'],'Existing function is not in this deployment receipt'
        assert current.get('Tags',{}).get('Project')==TAGS['Project'],'Existing function ownership mismatch'
        assert current['Configuration']['CodeSha256']==base64.b64encode(hashlib.sha256(blob).digest()).decode(),'Existing function code differs'
    except lam.exceptions.ResourceNotFoundException:
        response=lam.create_function(FunctionName=NAME,Runtime='python3.12',Role=ROLE,Handler='radar_lambda.handler',Code={'ZipFile':blob},Timeout=10,MemorySize=512,Architectures=['x86_64'],Publish=True,Environment={'Variables':{'RADAR_TABLE':TABLE,'RADAR_DEMO_EXPIRES_AT':EXPIRES}},Tags=TAGS,Description='Read-only assessment serving; preserves verified dated Radar boards')
        state['function_arn']=response['FunctionArn'];save(state,args.state)
    lam.get_waiter('function_active_v2').wait(FunctionName=NAME)
    lam.put_function_concurrency(FunctionName=NAME,ReservedConcurrentExecutions=2)
    group=f'/aws/lambda/{NAME}'
    try:logs.create_log_group(logGroupName=group,tags=TAGS)
    except logs.exceptions.ResourceAlreadyExistsException:pass
    logs.put_retention_policy(logGroupName=group,retentionInDays=7)
    # Invoke privately before granting the public gateway permission to call the function.
    for path in ['/health','/api/status','/api/boards']:
        event={'version':'2.0','routeKey':'$default','rawPath':path,'rawQueryString':'mode=weekly' if path=='/api/boards' else '', 'headers':{'host':'preflight.local','x-forwarded-proto':'https'},'requestContext':{'http':{'method':'GET','path':path,'sourceIp':'127.0.0.1','protocol':'HTTP/1.1'},'stage':'$default'},'isBase64Encoded':False}
        response=lam.invoke(FunctionName=NAME,Payload=json.dumps(event).encode())
        payload=json.loads(response['Payload'].read())
        assert not response.get('FunctionError') and payload.get('statusCode')==200,(path,payload)
        if path=='/api/status':
            body=json.loads(payload['body']);assert body['ready'] and body['version']==VERSION
        if path=='/api/boards':
            body=json.loads(payload['body']);assert body['version']==VERSION and body['items']
    state['private_preflight']='passed';save(state,args.state)
    if not state.get('api_id'):
        found=[x for x in api.get_apis().get('Items',[]) if x['Name']==NAME]
        assert not found,'An API with the intended name exists without a local receipt'
        response=api.create_api(Name=NAME,ProtocolType='HTTP',Tags=TAGS,Description='Public read-only Radar assessment endpoint; existing dated DynamoDB data')
        state['api_id']=response['ApiId'];state['url']=response['ApiEndpoint'];save(state,args.state)
    aid=state['api_id'];arn=state['function_arn']
    statement='radar-demo-http-api'
    try:
        policy=json.loads(lam.get_policy(FunctionName=NAME)['Policy'])
        present=[s for s in policy['Statement'] if s['Sid']==statement]
    except lam.exceptions.ResourceNotFoundException:present=[]
    # Scope invocation to this API in the Learner Lab account.
    source_arn=f'arn:aws:execute-api:{REGION}:{ACCOUNT}:{aid}/*/*'
    if not present:
        lam.add_permission(FunctionName=NAME,StatementId=statement,Action='lambda:InvokeFunction',Principal='apigateway.amazonaws.com',SourceArn=source_arn,SourceAccount=ACCOUNT)
    else:assert present[0]['Condition']['ArnLike']['AWS:SourceArn']==source_arn
    if not state.get('integration_id'):
        response=api.create_integration(ApiId=aid,IntegrationType='AWS_PROXY',IntegrationUri=arn,PayloadFormatVersion='2.0',TimeoutInMillis=12000)
        state['integration_id']=response['IntegrationId'];save(state,args.state)
    if not state.get('route_id'):
        response=api.create_route(ApiId=aid,RouteKey='$default',Target='integrations/'+state['integration_id'],AuthorizationType='NONE')
        state['route_id']=response['RouteId'];save(state,args.state)
    if not state.get('stage_created'):
        api.create_stage(ApiId=aid,StageName='$default',AutoDeploy=True,DefaultRouteSettings={'ThrottlingBurstLimit':10,'ThrottlingRateLimit':2.0},Tags=TAGS)
        state['stage_created']=True;save(state,args.state)
    state['verified_configuration']={'function':{k:lam.get_function_configuration(FunctionName=NAME)[k] for k in ['Runtime','Handler','MemorySize','Timeout','State','CodeSha256']},'reserved_concurrency':lam.get_function_concurrency(FunctionName=NAME)['ReservedConcurrentExecutions'],'stage':api.get_stage(ApiId=aid,StageName='$default')['DefaultRouteSettings']}
    save(state,args.state)
    print(json.dumps({'url':state['url']+'/?mode=weekly','expires_at':EXPIRES,'private_preflight':state['private_preflight'],'state':str(args.state)},indent=2))

if __name__=='__main__':main()
