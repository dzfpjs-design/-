import {FlowPath, StepBrief, destinationLabel} from './HandlingPreview';
import MqttUnitQualityWorkspace from './MqttUnitQualityWorkspace';
import {AudioStreamWorkspacePanel} from './AudioSourcePanel';
import WorkflowAbilityRecovery from './WorkflowAbilityRecovery';
import BusinessDataStudio from './BusinessDataStudio';
import RuntimeDocumentStudio from './RuntimeDocumentStudio';
import InstanceBusinessHome from './InstanceBusinessHome';
import InstanceCapabilityOverview from './InstanceCapabilityOverview';
import GraphTaskPanel from './GraphTaskPanel';
import NativeSensorEvidence from './NativeSensorEvidence';
import NativeSensorAnalysis from './NativeSensorAnalysis';
import GraphHumanBudgetPanel from './GraphHumanBudgetPanel.jsx';
import ApprovalSettingsV175 from './ApprovalSettingsV175';
import SimulationIntegrationV176 from './SimulationIntegrationV176';
import TaskApprovalPanelV175 from './TaskApprovalPanelV175';
import SameGoalAdviceV310 from './SameGoalAdviceV310.jsx';
import {isManagedApprovalTask,approvalExecutionAllowed} from './layered-approval-v175.mjs';
import {readWorkspaceBuckets} from './graph-task-controller.mjs';
import {createWorkspaceReadCoalescerV142,WORKSPACE_READ_STALE_V142} from './workspace-read-coalescer-v142.mjs';
import RetainedWorkspaceSectionV142 from './RetainedWorkspaceSectionV142';
import RegionBindingEvidence from './RegionBindingEvidence';
import {preserveQuerySeed} from './native-query-proposal-contract.mjs';
import RelationWorkspace from './RelationWorkspace';
import NativeRelationEditor from './NativeRelationEditor';
import TaskGoalFields from './TaskGoalFields';
import ToolGoalCriteria from './ToolGoalCriteria';
import NativeQueryEditor from './NativeQueryEditor';
import {nativeQueryMetadata} from './native-query-contract.mjs';
import {workflowNoteSnapshot,workflowNoteSnapshotMatches,workflowNoteCacheMatchesSent,workflowTaskRefreshPolicy,workflowRemoteDraftChanged,readWorkflowNoteRecovery,preserveWorkflowNoteRecovery} from './native-step-execution-contract.mjs';
import {nativeGoalToolMetadata} from './native-goal-contract.mjs';
import {defaultNativeGoal,buildNativeGoal,taskGoalMetadata} from './native-goal-contract.mjs';
import {numericObjectField,fieldUnit} from './setup-object-proposals.mjs';
import NativeGoalStudio from './NativeGoalStudio';
import WorkflowCancellation from './WorkflowCancellation';
import DataNeedStudio from './DataNeedStudio';
import LinkedSignalReviews from './LinkedSignalReviews';
import {mayReviseCompletion} from './workflow-completion.mjs';
import {audioFields} from './workflow-audio-form.mjs';
import {TaskAudioPicker,WorkflowTaskAudio} from './WorkflowAudio';
import SoundInputPanel from './SoundInputPanel';
import WorkflowTaskSound from './WorkflowTaskSound';
import {comparisonFields,comparisonRequired as requiresComparison} from './comparison-form.mjs';
import TaskPixelPairPickerV250 from './TaskPixelPairPickerV250.jsx';
import TaskPixelResultsV250 from './TaskPixelResultsV250.jsx';
import {taskPixelContext,taskPixelBusinessCandidate,taskPixelPairFields,checkedTaskPixelOptions} from './task-pixel-pair-v250.mjs';
import {pixelCanonical} from './pixel-change-v249-protocol.mjs';
import WorkflowTaskComparison from './WorkflowTaskComparison';
import {TaskScenePicker,WorkflowTaskScenes} from './WorkflowScenes';
import AbilityResult from './AbilityResult';
import AudioDailyStudio from './AudioDailyStudio';
import InstanceObservationDayV216 from './InstanceObservationDayV216.jsx';
import DailyTaskIntentsPanel from './DailyTaskIntentsPanel.jsx';
import {InstanceObservationQueryEntryV262 as InstanceMaterialQueryPanel} from './InstanceMaterialQueryPanel.jsx';
import {hasSourceQueryLocalState} from './source-query-v2.mjs';
import {hasDailyIntentLocalState} from './daily-task-intents-v226.mjs';
import MediaDailyDelivery from './MediaDailyDelivery';
import ImageryDailyStudio from './ImageryDailyStudio';
import LocalObservationStudio from './LocalObservationStudio';
import NativeReceiptStudio from './NativeReceiptStudio';
import PixelMachineStudioV250 from './PixelMachineStudioV250.jsx';
import NativeGraphSourcesPanelV136 from './NativeGraphSourcesPanelV136';
import LearnedGraphSourcesPanelV141 from './LearnedGraphSourcesPanelV141';
import MqttDailyStudio from './MqttDailyStudio';
import ObjectStateStudio from './ObjectStateStudio';
import MonitorSchedulingStudioV253 from './MonitorSchedulingStudioV253.jsx';
import {assertCandidateQueryDraftSavedV140} from './native-candidate-query-v139.mjs';
import {assertImageryDraftSavedV163} from './saved-imagery-reassessment-contract-v163.mjs';
import SignalStudio from './SignalStudio';
import SignalDualInbox,{SignalResponseAcknowledgement} from './SignalDualHandoffs';
import {dualTaskSlot} from './signal-dual-contract.mjs';
import {scopedPreparationRequester} from './understanding-preparation-contract.mjs';
import SignalTaskEvidence from './SignalTaskEvidence';
import EvidenceAssessmentStudio from './EvidenceAssessmentStudio';
import {hasSupplementRecoveryLocalKeys} from './supplement-approval-v245-protocol.mjs';
import {TaskImagePicker,WorkflowTaskImages} from './WorkflowImages';
import WorkflowAutomaticStep from './WorkflowAutomaticStep';
import DailyFrameAssessmentPanel from './DailyFrameAssessmentPanel';
import React,{useEffect,useRef,useState} from 'react';
import TaskObjectChoices from './TaskObjectChoices';
import GraphTaskInputs from './GraphTaskInputs';
import {checkedTaskInputMetadata,checkedTaskInputDraft,createTaskInputDraft,buildTaskGraphInputs,persistTaskCreation,lookupTaskCreation,readTaskForm,saveTaskForm,completeTaskCreation,preserveTaskInputDraft,readTaskInputHistory,readTaskCreation,retireTaskCreation,preserveTaskFormJournal,readTaskFormJournals,taskCreationJSON,migrateLegacyTaskCreation,taskInputHistoryLabel} from './graph-task-inputs.mjs';
import {numericDisplay,embedRequestJSON} from './typed-numbers-v132.mjs';
import {buildObjectAttributes,prepareObjectRequest,objectRequestJSON,objectRequestBody,readObjectRequest,persistObjectRequest,lookupObjectRequest,retireObjectRequest,settleObjectRequest,preserveObjectInputDraft,enumerateObjectInputDrafts,readObjectInputDraftCandidate,objectInputFormJSON} from './object-request-v132.mjs';
import {taskObjectState,taskObjectSelectionIssues,assertTaskObjectSelection} from './entity-release-contract.mjs';
import {json,remoteURL} from './runtime-api';
import PerceptionTaskEvidence from './PerceptionTaskEvidence';
const savedForms=key=>{try{const saved=readTaskForm(localStorage,key);if(saved.selectedObjects!==undefined&&(!Array.isArray(saved.selectedObjects)||saved.selectedObjects.some(id=>typeof id!=='string'||!id)||new Set(saved.selectedObjects).size!==saved.selectedObjects.length))return {...saved,selectedObjects:[],invalid:true};if(saved.goalForm&&(!Array.isArray(saved.goalForm.fields)||typeof saved.goalForm.enabled!=='boolean'||typeof saved.goalForm.purpose!=='string'))return {...saved,goalForm:{...defaultNativeGoal(),enabled:true},invalid:true};return saved;}catch{return {invalid:true};}};
const statuses={approval_draft:'待提交审批',approval_in_review:'逐级审批中',approval_returned:'已退回修改',approval_withdrawn:'已撤回',approval_approved:'审批通过，待明确开始',approval_accepted:'独立验收通过',approval_acceptance_returned:'验收退回',workflow_queued:'等待后台处理',workflow_running:'后台处理中',workflow_failed:'处理失败',workflow_blocked:'需要核对执行条件',workflow_waiting:'等待处理',workflow_completed:'流程已完成',workflow_cancelled:'已取消',workflow_pending:'设备线索待核查'};
const text=x=>typeof x==='boolean'?(x?'是':'否'):String(x??'未填写');
const objectName=(obj,catalog)=>{const type=catalog.find(t=>t.key===obj.entity_type);return type?.fields.filter(f=>f.required&&f.kind==='文本').map(f=>obj.attributes[f.key]).find(Boolean)||'未命名对象';};
export default function BusinessWorkspace({instanceId,account,Btn,Field,onBack,onRegisterGuard}){
 const homeHeading=useRef(null), objectArea=useRef(null), manageArea=useRef(null), resourceArea=useRef(null);
 function revealArea(ref) {
  const el=ref.current;
  if(!el)return;
  el.open=true;
  el.scrollIntoView?.({block:'start'});
 }
 const observationOverviewTarget=useRef(null),deviceOverviewTarget=useRef(null),documentsOverviewTarget=useRef(null),tasksOverviewTarget=useRef(null);
 const openRetainedOverviewTarget=target=>{if(!target.current)return false;target.current.open=true;target.current.scrollIntoView?.({block:'start'});return true;};
 function openOverviewDocuments(){if(!documentsOverviewTarget.current)return false;setRuntimeDocumentsOpen(true);documentsOverviewTarget.current.scrollIntoView?.({block:'start'});return true;}
 function openOverviewTasks(){if(!tasksOverviewTarget.current)return false;setLegacyTasksOpen(true);tasksOverviewTarget.current.scrollIntoView?.({block:'start'});return true;}
 const [businessDataOpen,setBusinessDataOpen]=useState(false),businessDataGuard=useRef(null);
 const [runtimeDocumentsOpen,setRuntimeDocumentsOpen]=useState(false),runtimeDocumentsGuard=useRef(null);
 const [simulationOpen,setSimulationOpen]=useState(false);
 const dailyScope={actor_id:account.user_id,workspace_id:account.workspace_id,instance_id:instanceId},dailyGuard=useRef(null),[dailyOpen,setDailyOpen]=useState(()=>hasDailyIntentLocalState(localStorage,dailyScope)),[dailyMounted,setDailyMounted]=useState(()=>hasDailyIntentLocalState(localStorage,dailyScope));
 const instanceQueryGuard=useRef(null),[materialQueryOpen,setMaterialQueryOpen]=useState(()=>hasSourceQueryLocalState(localStorage,dailyScope)),[materialQueryMounted,setMaterialQueryMounted]=useState(()=>hasSourceQueryLocalState(localStorage,dailyScope)),[materialIdentityDenied,setMaterialIdentityDenied]=useState(false);
 function registerInstanceQueryGuard(fn,previous){if(fn||!previous||instanceQueryGuard.current===previous)instanceQueryGuard.current=fn;combineApprovalGuards();}
 async function materialQueryAvailable(){return originalFormScope.current===dualIdentity.current&&!materialIdentityDenied;}
 async function toggleMaterialQuery(){if(materialQueryOpen&&instanceQueryGuard.current&&!await instanceQueryGuard.current()){setError('资料问答的输入或原申请尚待保护与核对，当前面板保持打开。');return;}setMaterialQueryMounted(true);setMaterialQueryOpen(value=>!value);}
 function registerDailyGuard(fn,previous){if(fn||!previous||dailyGuard.current===previous)dailyGuard.current=fn;combineApprovalGuards();}
 const frameAssessmentGuard=useRef(null),sameGoalAdviceGuard=useRef(null),graphHumanBudgetGuard=useRef(null);
 const assessmentGuard=useRef(null);
 const objectStateGuard=useRef(null),localObservationGuard=useRef(null);
 const dataNeedGuard=useRef(null),pixelInputGuard=useRef(null),pixelResultsGuard=useRef(null),pixelMachineGuard=useRef(null),monitorSchedulingGuard=useRef(null),soundInputGuard=useRef(null),soundResultGuard=useRef(null),audioStreamGuard=useRef(null);
 const [audioStreamOpen,setAudioStreamOpen]=useState(false),[audioStreamMounted,setAudioStreamMounted]=useState(false),[focusAudioStream,setFocusAudioStream]=useState(null);
 function registerAudioStreamGuard(fn,previous){if(fn||!previous||audioStreamGuard.current===previous)audioStreamGuard.current=fn;combineApprovalGuards();}
 async function openAudioStream(iid,sid,checkEntry){if(iid!==instanceId||originalFormScope.current!==dualIdentity.current)throw Error('账号或实例已变化，请重新打开原音轨入口。');if(audioStreamGuard.current&&!await audioStreamGuard.current())throw Error('设备音轨的原输入尚未可靠保存，请先核对。');checkEntry?.();setAudioStreamMounted(true);setAudioStreamOpen(true);setFocusAudioStream(sid);}
 async function toggleAudioStreams(){if(audioStreamOpen&&audioStreamGuard.current&&!await audioStreamGuard.current()){setError('设备音轨设置或原采集申请尚待可靠保存，当前面板保持打开。');return;}setAudioStreamMounted(true);setAudioStreamOpen(value=>!value);}
 function registerSoundInputGuard(fn,previous){if(fn||!previous||soundInputGuard.current===previous)soundInputGuard.current=fn;combineApprovalGuards();}
 function registerSoundResultGuard(fn,previous){if(fn||!previous||soundResultGuard.current===previous)soundResultGuard.current=fn;combineApprovalGuards();}
 function registerMonitorSchedulingGuard(fn,previous){if(fn||!previous||monitorSchedulingGuard.current===previous)monitorSchedulingGuard.current=fn;combineApprovalGuards();}
 function registerPixelMachineGuard(fn,previous){if(fn||!previous||pixelMachineGuard.current===previous)pixelMachineGuard.current=fn;combineApprovalGuards();}
 function registerPixelInputGuard(fn,previous){if(fn||!previous||pixelInputGuard.current===previous)pixelInputGuard.current=fn;combineApprovalGuards();}
 function registerPixelResultsGuard(fn,previous){if(fn||!previous||pixelResultsGuard.current===previous)pixelResultsGuard.current=fn;combineApprovalGuards();}
 function registerDataNeedGuard(fn,previous){if(fn||!previous||dataNeedGuard.current===previous)dataNeedGuard.current=fn;combineApprovalGuards();}
 function registerObjectStateGuard(fn,previous){if(fn||!previous||objectStateGuard.current===previous)objectStateGuard.current=fn;combineApprovalGuards();}
 function registerLocalObservationGuard(fn,previous){if(fn||!previous||localObservationGuard.current===previous)localObservationGuard.current=fn;combineApprovalGuards();}
 function registerAssessmentGuard(fn,previous){if(fn||!previous||assessmentGuard.current===previous)assessmentGuard.current=fn;combineApprovalGuards();}
 function registerSameGoalAdviceGuard(fn,previous){if(fn||!previous||sameGoalAdviceGuard.current===previous)sameGoalAdviceGuard.current=fn;combineApprovalGuards();}
 function registerGraphHumanBudgetGuard(fn,previous){if(fn||!previous||graphHumanBudgetGuard.current===previous)graphHumanBudgetGuard.current=fn;combineApprovalGuards();}
 function registerFrameAssessmentGuard(fn,previous){if(fn||!previous||frameAssessmentGuard.current===previous)frameAssessmentGuard.current=fn;combineApprovalGuards();}
 async function frameAssessmentAvailable(){return originalFormScope.current===dualIdentity.current&&!!task?.id&&live.current?.task?.id===task.id;}
 async function dailyAvailable(){if(originalFormScope.current!==dualIdentity.current||busy||activeActions.current||live.current?.pendingAction||!assessmentGuard.current&&hasSupplementRecoveryLocalKeys(localStorage,account,instanceId))return false;for(const ref of [graphPanelGuard,approvalTaskGuard,approvalSettingsGuard,businessDataGuard,runtimeDocumentsGuard,frameAssessmentGuard,instanceQueryGuard,assessmentGuard,objectStateGuard,localObservationGuard,dataNeedGuard,pixelInputGuard,pixelResultsGuard,pixelMachineGuard,monitorSchedulingGuard,soundInputGuard,soundResultGuard,audioStreamGuard,sameGoalAdviceGuard,graphHumanBudgetGuard])if(ref.current&&!await ref.current())return false;return true;}
 async function toggleDaily(){if(dailyOpen&&dailyGuard.current&&!await dailyGuard.current()){setError('每日任务的准备稿或原操作尚待保护与核对，当前面板保持打开。');return;}setDailyMounted(true);setDailyOpen(value=>!value);}
 const [approvalSettingsOpen,setApprovalSettingsOpen]=useState(false),approvalTaskGuard=useRef(null),approvalSettingsGuard=useRef(null),graphPanelGuard=useRef(null);
 function combineApprovalGuards(){graphGuard.current=async()=>{if(!assessmentGuard.current&&hasSupplementRecoveryLocalKeys(localStorage,account,instanceId))return false;for(const ref of [graphPanelGuard,approvalTaskGuard,approvalSettingsGuard,businessDataGuard,runtimeDocumentsGuard,dailyGuard,frameAssessmentGuard,instanceQueryGuard,assessmentGuard,objectStateGuard,localObservationGuard,dataNeedGuard,pixelInputGuard,pixelResultsGuard,pixelMachineGuard,monitorSchedulingGuard,soundInputGuard,soundResultGuard,audioStreamGuard,sameGoalAdviceGuard,graphHumanBudgetGuard])if(ref.current&&!await ref.current())return false;return true;};}
 function registerRuntimeDocumentsGuard(fn){runtimeDocumentsGuard.current=fn;combineApprovalGuards();}
 async function toggleRuntimeDocuments(){if(runtimeDocumentsOpen&&runtimeDocumentsGuard.current&&!await runtimeDocumentsGuard.current()){setError('运行期资料仍在提交或填写未保存，请先核对后再收起。');return;}setRuntimeDocumentsOpen(value=>!value);}
 function registerBusinessDataGuard(fn){businessDataGuard.current=fn;combineApprovalGuards();}
 async function toggleBusinessData(){if(businessDataOpen&&businessDataGuard.current&&!await businessDataGuard.current()){setError('业务数据操作仍在核对或输入未保存，请先处理后再收起。');return;}setBusinessDataOpen(value=>!value);}
 function registerGraphPanelGuard(fn){graphPanelGuard.current=fn;combineApprovalGuards();}
 function registerApprovalTaskGuard(fn){approvalTaskGuard.current=fn;combineApprovalGuards();}
 function registerApprovalSettingsGuard(fn){approvalSettingsGuard.current=fn;combineApprovalGuards();}
 async function toggleApprovalSettings(){if(approvalSettingsOpen&&approvalSettingsGuard.current&&!await approvalSettingsGuard.current()){setError('审批设置的新输入尚未可靠保留，请先重试保存，当前页面保持打开。');return;}setApprovalSettingsOpen(value=>!value);}
 const formKey='ga-workflow-forms:'+account.workspace_id+':'+account.username+':'+instanceId,initial=useRef(savedForms(formKey));
 const objectScope={actor_id:account.user_id,workspace_id:account.workspace_id,instance_id:instanceId};
 const objectInitial=useRef((()=>{try{return {action:readObjectRequest(localStorage,formKey,objectScope)};}catch(e){return {error:e.message};}})());
 const [objectLookup,setObjectLookup]=useState(null),[objectRecoveryIssue,setObjectRecoveryIssue]=useState(objectInitial.current.error||''),[objectDrafts,setObjectDrafts]=useState(null);
 const [goalForm,setGoalForm]=useState({...defaultNativeGoal(),enabled:true,...initial.current.goalForm});
 const [videoHandoff,setVideoHandoff]=useState(initial.current.videoHandoff||null);
 const [videoLinkedTask,setVideoLinkedTask]=useState(null);
 const [graphInputDraft,setGraphInputDraft]=useState(initial.current.graphInputDraft||null),[graphInputInfo,setGraphInputInfo]=useState(null),[graphDraftSafe,setGraphDraftSafe]=useState(true),[creationStatus,setCreationStatus]=useState(initial.current.creationStatus||null);
 const monitorPolicyOptions=useRef({});
 const [taskFormHistory,setTaskFormHistory]=useState(null),[inputHistory,setInputHistory]=useState(null),[inputHistoryLimit,setInputHistoryLimit]=useState(10),taskFormFlush=useRef(null),taskDraftOwner=useRef(crypto.randomUUID());
 const [adviceAssessment,setAdviceAssessment]=useState(null),[dualProof,setDualProof]=useState(null);
 const [legacyTasksOpen,setLegacyTasksOpen]=useState(false);
 const [taskMinimized,setTaskMinimized]=useState(false);
 const dualIdentityKey=JSON.stringify([account.user_id,account.workspace_id,account.role,instanceId]),dualIdentity=useRef(dualIdentityKey);dualIdentity.current=dualIdentityKey;const originalFormScope=useRef(dualIdentityKey);
 function assertCandidateDraftsSaved(){const [user_id,workspace_id,,instance_id]=JSON.parse(dualIdentity.current);assertCandidateQueryDraftSavedV140({user_id,workspace_id},instance_id);return assertImageryDraftSavedV163({user_id,workspace_id},instance_id);}
 const [goalToolOptions,setGoalToolOptions]=useState(null),[goalToolRefresh,setGoalToolRefresh]=useState(0);
 const [instance,setInstance]=useState(null),[release,setRelease]=useState(null),[objects,setObjects]=useState([]),[tasks,setTasks]=useState([]),[task,setTask]=useState(null),[loading,setLoading]=useState(true),[busy,setBusy]=useState(false),[error,setError]=useState(''),[notice,setNotice]=useState('');
 const [objectReadIssue,setObjectReadIssue]=useState('正在核对当前对象和执行条件…'),[historyReadIssue,setHistoryReadIssue]=useState(''),workspaceReads=useRef(0);
 const [questionDirectory,setQuestionDirectory]=useState({tasks:null,objects:null});
 const completionGate=useRef(objectReadIssue);completionGate.current=objectReadIssue;
 function requireFreshCompletion(){if(completionGate.current)throw Error('处理说明仍保留；当前执行条件尚未核实，未继续流程：'+completionGate.current);}
 const [type,setType]=useState(initial.current.type||''),[attributes,setAttributes]=useState(initial.current.attributes||{}),[reference,setReference]=useState(initial.current.reference||''),[showObject,setShowObject]=useState(!!initial.current.showObject||!!objectInitial.current.action),[showTask,setShowTask]=useState(!!initial.current.showTask),[business,setBusiness]=useState(initial.current.business||''),[title,setTitle]=useState(initial.current.title||''),[selectedObjects,setSelectedObjects]=useState(initial.current.selectedObjects||[]),[creationAction,setCreationAction]=useState(initial.current.creationAction||null),[objectAction,setObjectAction]=useState(initial.current.objectAction||objectInitial.current.action||null);
 const [note,setNote]=useState(''),[branch,setBranch]=useState(''),[override,setOverride]=useState(''),[dirty,setDirty]=useState(false),[recovered,setRecovered]=useState(null),[pendingAction,setPendingAction]=useState(null),[cancelOpen,setCancelOpen]=useState(false),[permissionIssue,setPermissionIssue]=useState(null),[switchTarget,setSwitchTarget]=useState(null),[verdict,setVerdict]=useState(''),[observations,setObservations]=useState([]),[daily,setDaily]=useState([]);
 const [comparisonScenes,setComparisonScenes]=useState(initial.current.comparisonScenes||[]),[comparisonConfirmed,setComparisonConfirmed]=useState(!!initial.current.comparisonConfirmed),[comparisonBusy,setComparisonBusy]=useState(false);
 const [selectedAudio,setSelectedAudio]=useState(initial.current.selectedAudio||[]),[audioBusy,setAudioBusy]=useState(false);
 const [selectedSounds,setSelectedSounds]=useState(initial.current.selectedSounds||[]);
 const [selectedScenes,setSelectedScenes]=useState(initial.current.selectedScenes||[]),[sceneBusy,setSceneBusy]=useState(false);
 const [selectedImages,setSelectedImages]=useState(initial.current.selectedImages||[]),[imageBusy,setImageBusy]=useState(false);
 const [pixelPairDraft,setPixelPairDraft]=useState(initial.current.pixelPairDraft||null),[pixelInputInfo,setPixelInputInfo]=useState(null),[pixelInputStatus,setPixelInputStatus]=useState(null);
 const goalToolsKey=JSON.stringify([account.workspace_id,account.user_id,account.username,account.role,instanceId,release?.id||'',business]);
 const taskGraphBusiness=release?.snapshot?.businesses?.find(row=>row.id===business),needsGraphInputs=taskGraphBusiness?.execution_mode==='confirmed_graph_workflow';
 const pixelContext=release?.id&&business?taskPixelContext(instanceId,release.id,business):null,pixelCandidate=!!pixelContext&&taskPixelBusinessCandidate(taskGraphBusiness),pixelInputScopeKey=JSON.stringify([dualIdentityKey,pixelContext]),pixelInputMetadata=pixelInputInfo?.scopeKey===pixelInputScopeKey?pixelInputInfo.value:null,pixelFormPin=JSON.stringify([pixelInputScopeKey,pixelPairDraft,selectedObjects,selectedImages]),currentPixelForm=useRef(pixelFormPin);currentPixelForm.current=pixelFormPin;
 const graphInputScope={actor_id:account.user_id,workspace_id:account.workspace_id,instance_id:instanceId,release_id:release?.id||'',business_id:business,configuration_hash:release?.configuration_hash||''},graphInputScopeKey=JSON.stringify(graphInputScope);
 const graphInputMetadata=graphInputInfo?.scopeKey===graphInputScopeKey?graphInputInfo.value:null,graphInputReadError=graphInputInfo?.scopeKey===graphInputScopeKey?graphInputInfo.error:'';
 useEffect(()=>{
  if(!needsGraphInputs||!release?.id||!business){setGraphInputInfo(null);return;}
  const controller=new AbortController(),stamp=graphInputScopeKey;setGraphInputInfo({scopeKey:stamp,value:null,error:''});
  dualJSON('/workspace/instances/'+encodeURIComponent(instanceId)+'/graph-task-inputs?release_id='+encodeURIComponent(release.id)+'&business_id='+encodeURIComponent(business),{signal:controller.signal})
   .then(value=>{if(!controller.signal.aborted)setGraphInputInfo({scopeKey:stamp,value:checkedTaskInputMetadata(value,graphInputScope),error:''});})
   .catch(error=>{if(!controller.signal.aborted)setGraphInputInfo({scopeKey:stamp,value:null,error:error.message});});
  return()=>controller.abort();
 },[graphInputScopeKey,needsGraphInputs]);
 const taskPanel=useRef(),nativeSourcePanel=useRef(null),nativeSourceProtected=useRef(false),learnedSourceProtected=useRef(false),learnedDataProtected=useRef(false),graphGuard=useRef(null),relationGuard=useRef(null),queryGuard=useRef(null),ackGuard=useRef(null),routingGuard=useRef(null),activeActions=useRef(0),taskReads=useRef(0),taskNavigation=useRef(null);
 if(!graphGuard.current)combineApprovalGuards();
 const workspaceReader=useRef(null);
 function readerForScope(){if(!workspaceReader.current||workspaceReader.current.scopeKey!==dualIdentityKey||workspaceReader.current.disposed){workspaceReader.current?.reader.dispose();workspaceReader.current={scopeKey:dualIdentityKey,reader:createWorkspaceReadCoalescerV142(),disposed:false};}return workspaceReader.current;}
 useEffect(()=>{const owner=readerForScope();return()=>{owner.disposed=true;owner.reader.dispose();if(workspaceReader.current===owner)workspaceReader.current=null;};},[dualIdentityKey]);
 useEffect(()=>{setLegacyTasksOpen(false);},[task?.id]);
 useEffect(()=>{
  if(!release?.id||!business)return;const controller=new AbortController(),original=goalToolsKey;
  setGoalToolOptions(null);
  json('/workspace/instances/'+encodeURIComponent(instanceId)+'/businesses/'+encodeURIComponent(business)+'/goal-tool-options?release_id='+encodeURIComponent(release.id),{signal:controller.signal}).then(value=>{
   if(controller.signal.aborted)return;if(value.schema!=='native-goal-tools-v1'||value.instance_id!==instanceId||value.release_id!==release.id||value.business_id!==business||typeof value.hash!=='string'||!value.hash||(release.configuration_hash&&value.configuration_hash!==release.configuration_hash))throw Error('返回的业务工具清单与所选版本不一致');
   const checked=nativeGoalToolMetadata(value),query=nativeQueryMetadata(value);setGoalToolOptions({scopeKey:original,tools:checked.tools,error:checked.error,query_tools:query.tools,query_tools_error:query.error,package_id:value.package_id,relation_types:value.relation_types,relation_types_error:value.relation_types_error,entities:value.entities,entities_truncated:value.entities_truncated});
  }).catch(e=>{if(!controller.signal.aborted)setGoalToolOptions({scopeKey:original,tools:[],error:e.message,query_tools:[],query_tools_error:e.message,relation_types_error:e.message});});
  return()=>controller.abort();
 },[goalToolsKey,goalToolRefresh,objects.map(object=>object.id+':'+object.version).sort().join('|')]);
 const approvalFocus=!!task&&isManagedApprovalTask(task)&&!approvalExecutionAllowed(task);
 function showTaskLocation(identity){
  const base='?view=workspace&workspace='+encodeURIComponent(account.workspace_id)+'&instance='+encodeURIComponent(instanceId);
  history.replaceState(null,'',identity?base+'&task='+encodeURIComponent(identity):base);
 }
 function returnToInbox(){
  showTaskLocation(null);
  setTaskMinimized(true);
  homeHeading.current?.focus?.({preventScroll:true});
  homeHeading.current?.scrollIntoView?.({block:'start'});
 }
 function resumeTask(id){
  showTaskLocation(id);
  if(taskMinimized)setTaskMinimized(false);
  else focusCurrentTask();
 }
 function focusCurrentTask(){
  taskPanel.current?.focus?.({preventScroll:true});
  taskPanel.current?.scrollIntoView?.({block:'start'});
 }
 useEffect(()=>{if(task?.id&&!taskMinimized)focusCurrentTask();},[task?.id,taskMinimized,approvalFocus,task?.workflow_runtime?.current_step_id]);
 useEffect(()=>{if(adviceAssessment&&resourceArea.current)resourceArea.current.open=true;},[adviceAssessment]);
 const live=useRef();live.current={task,note,branch,override,dirty,verdict,pendingAction};const noteKey=id=>'ga-workflow-note:'+account.workspace_id+':'+account.username+':'+id;
 async function load({freshAfterCurrent=true}={}){
  const sequence=++workspaceReads.current,stamp=dualIdentityKey,owner=readerForScope(),request=scopedPreparationRequester(account,json),capturedInstance=instanceId;
  const accept=()=>sequence===workspaceReads.current&&dualIdentity.current===stamp&&originalFormScope.current===stamp&&workspaceReader.current===owner&&!owner.disposed;
  await owner.reader.load({actor_id:account.user_id,workspace_id:account.workspace_id,role:account.role,instance_id:capturedInstance},callbacks=>readWorkspaceBuckets(request,capturedInstance,callbacks),{
   freshAfterCurrent,isCurrent:accept,
   onHistory:([t,v,d])=>{if(!accept())return;setTasks(t.status==='fulfilled'?t.value:[]);setQuestionDirectory(old=>({...old,tasks:t.status==='fulfilled'?stamp:null}));setObservations(v.status==='fulfilled'?v.value:[]);setDaily(d.status==='fulfilled'?d.value:[]);setHistoryReadIssue([t.status==='rejected'?'历史任务暂未读到：'+t.reason.message:'',v.status==='rejected'?'候选记录暂未读到：'+v.reason.message:'',d.status==='rejected'?'日整理记录暂未读到：'+d.reason.message:''].filter(Boolean).join('；'));setLoading(false);},
   onCurrent:([all,versions,o])=>{
    if(!accept())return;const i=all.status==='fulfilled'?all.value.find(item=>item.id===instanceId):null,active=i&&versions.status==='fulfilled'?versions.value.find(item=>item.id===i.active_release_id):null;
    setInstance(i||null);setRelease(active||null);
    if(active){setType(old=>old||active.snapshot.object_types[0]?.key||'');setBusiness(old=>old||i.enabled_business_ids[0]||'');}
    if(o.status==='fulfilled'&&i&&active){setObjects(o.value);setQuestionDirectory(old=>({...old,objects:stamp}));setObjectReadIssue('');}
    else{setObjects([]);setQuestionDirectory(old=>({...old,objects:null}));setObjectReadIssue(o.status==='rejected'?o.reason.message:all.status==='rejected'?all.reason.message:versions.status==='rejected'?versions.reason.message:'当前已启用版本无法读取，暂不能新建或推进任务。');}
   },
  }).catch(error=>{if(!accept())throw Object.assign(Error('旧业务读取已被当前范围或后续读取替代，原输入保留。'),{code:WORKSPACE_READ_STALE_V142});throw error;});
  if(accept())setLoading(false);
 }
 useEffect(()=>{if(originalFormScope.current!==dualIdentityKey)return;try{taskFormFlush.current();setGraphDraftSafe(true);}catch(e){setGraphDraftSafe(false);setError(e.message);}},[type,attributes,reference,showObject,showTask,business,title,selectedObjects,selectedImages,selectedAudio,selectedSounds,selectedScenes,comparisonScenes,comparisonConfirmed,pixelPairDraft,goalForm,graphInputDraft,creationStatus,creationAction,objectAction,dualIdentityKey,videoHandoff]);
 useEffect(()=>{const leave=event=>{try{taskFormFlush.current();}catch{event.preventDefault();event.returnValue='';}};window.addEventListener('beforeunload',leave);return()=>window.removeEventListener('beforeunload',leave);},[]);
 useEffect(()=>{let active=true;const stamp=dualIdentityKey;load({freshAfterCurrent:false}).catch(e=>{if(active&&dualIdentity.current===stamp&&e.code!==WORKSPACE_READ_STALE_V142){setError(e.message);setLoading(false);}});const identity=new URLSearchParams(location.search).get('task');if(identity)choose(identity).catch(e=>{if(active&&dualIdentity.current===stamp)setError(e.message);});return()=>{active=false;};},[dualIdentityKey]);
 useEffect(()=>{let alive=true,running=false;const stamp=dualIdentityKey,timer=setInterval(async()=>{if(running)return;running=true;try{const old=live.current,results=await Promise.allSettled([load({freshAfterCurrent:false}),old.task?refreshCurrentTask(old.task.id,false):Promise.resolve()]);for(const result of results)if(result.status==='rejected'&&result.reason.code!==WORKSPACE_READ_STALE_V142)throw result.reason;}catch(e){if(alive&&dualIdentity.current===stamp){markPermissionIssue(e);setError('业务收件暂无法更新：'+e.message+' 已保存的处理说明仍保留。');}}finally{running=false;}},3000);return()=>{alive=false;clearInterval(timer);};},[dualIdentityKey]);
 useEffect(()=>{onRegisterGuard?.(async()=>{try{assertCandidateDraftsSaved();taskFormFlush.current();if(nativeSourceProtected.current)throw Error('语音来源的新输入尚未保存或原操作正在核对，请先完成保存。');if(learnedSourceProtected.current)throw Error('变化候选来源的新输入尚未保存或原操作正在核对，请先完成保存。');if(learnedDataProtected.current)throw Error('原变化候选的数据接收仍待核对，请先读取原结果。');if(graphGuard.current&&!await graphGuard.current())throw Error('完整流程人稿尚未保存在本机，请先重试保存。');await saveNote();assertCandidateDraftsSaved();if(live.current.dirty||live.current.pendingAction)throw Error('保存期间仍有新输入或原提交待核，已保留本页内容；请先保存或核对后再离开。');if(relationGuard.current)await relationGuard.current();if(queryGuard.current)await queryGuard.current();if(ackGuard.current&&!await ackGuard.current())throw Error('接收说明尚未保存在本机，请先重试保存。');if(routingGuard.current&&!await routingGuard.current())throw Error('交接授权表单尚未保存在本机，请先重试保存。');if(graphGuard.current&&!await graphGuard.current())throw Error('离开前新增的人稿尚未保存在本机，请先重试保存。');if(nativeSourceProtected.current)throw Error('离开前新增的语音来源输入尚未保存，请先重试保存。');if(learnedSourceProtected.current)throw Error('离开前新增的变化候选来源输入尚未保存，请先重试保存。');if(learnedDataProtected.current)throw Error('离开前原变化候选的数据接收仍待核对，请先读取原结果。');assertCandidateDraftsSaved();return true;}catch(e){setError(e.message);return false;}});return()=>onRegisterGuard?.(null);},[]);
 function markPermissionIssue(e){if([401,403].includes(e.status)&&(!e.task_id||e.task_id===live.current.task?.id))setPermissionIssue({task_id:e.task_id||live.current.task?.id,reason:e.message});}
 async function act(fn){activeActions.current++;setBusy(true);setError('');try{await fn();}catch(e){if(e.code!==WORKSPACE_READ_STALE_V142){markPermissionIssue(e);if(!e.task_id||e.task_id===live.current.task?.id)setError(e.message);}}finally{activeActions.current--;setBusy(activeActions.current>0);}}
 function preserveHumanDraft(){const current=live.current;if(current.task&&(current.dirty||current.pendingAction))archiveNote(current.task.id,workflowNoteSnapshot(current));}
 function noteRecoveryScope(identity){return {workspace_id:account.workspace_id,user_id:account.user_id,username:account.username,task_id:identity};}
 function noteRecoveryKey(identity){return 'ga-workflow-note-recovery:'+JSON.stringify([account.workspace_id,account.user_id,account.username,identity]);}
 function archiveNote(identity,draft){const result=preserveWorkflowNoteRecovery(localStorage,noteRecoveryKey(identity),noteRecoveryScope(identity),draft,new Date().toISOString());setRecovered({drafts:result.drafts});return result;}
 function localNote(value,nextBranch=branch,nextOverride=override,nextVerdict=verdict){if(!task)return;try{localStorage.setItem(noteKey(task.id),JSON.stringify({step_id:task.workflow_runtime.current_step_id,note:value,branch:nextBranch,override:nextOverride,verdict:nextVerdict,pending:true}));setError('');}catch{setError('本地恢复缓存无法写入，请先保存到服务器再离开。');}live.current={...live.current,note:value,branch:nextBranch,override:nextOverride,verdict:nextVerdict,dirty:true};setNote(value);setDirty(true);}
 async function choose(identity,preserveLocal=false,entryCheck=null){
  const checkEntry=()=>{entryCheck?.();assertCandidateDraftsSaved();};checkEntry();
  const sequence=++taskReads.current;taskNavigation.current={sequence,identity};let archived=null;try{
  const source=live.current,unsaved=!!(source.dirty||source.pendingAction),readOnly=!!(permissionIssue&&permissionIssue.task_id===source.task?.id)||source.task?.permissions?.can_save_note===false||(source.task?.permissions?.current_actor_role||account.role)==='viewer';
  if(graphGuard.current&&!await graphGuard.current())throw Error('完整流程人稿尚未保存在本机，未切换任务。');checkEntry();
  if(preserveLocal){
   if(!source.task||switchTarget?.source_id!==source.task.id||switchTarget.target_id!==identity)throw Error('待切换任务已有变化，请重新选择；原说明保留。');
   archived=workflowNoteSnapshot(source);archiveNote(source.task.id,archived);
   const encoded=JSON.stringify(archived),cached=localStorage.getItem(noteKey(source.task.id));if(cached===null){localStorage.setItem(noteKey(source.task.id),encoded);if(localStorage.getItem(noteKey(source.task.id))!==encoded)throw Error('本机说明恢复记录未能读回，尚未切换任务。');}
  }else{
   if(unsaved&&(readOnly||source.pendingAction||source.task.manual_draft_conflict)){setSwitchTarget({source_id:source.task.id,target_id:identity});throw Error('当前说明无法直接保存，或原提交仍待核对。可先保留本机草稿再切换；不会认定服务器已保存。');}
   try{if(source.dirty)await saveNote();checkEntry();}catch(e){if([401,403].includes(e.status))setSwitchTarget({source_id:source.task.id,target_id:identity});throw e;}
   if(live.current.dirty)throw Error('保存期间又有新输入，原说明及恢复记录已保留；请先保存最新输入再打开任务。');
  }
  if(routingGuard.current&&!await routingGuard.current())throw Error('交接授权表单尚未保存在本机，未切换任务。');checkEntry();
  if(ackGuard.current&&!await ackGuard.current())throw Error('接收说明尚未保存在本机，未切换任务。');checkEntry();
  if(queryGuard.current)await queryGuard.current();checkEntry();
  const previous=live.current.task?.id,value=await (entryCheck?dualJSON('/workspace/tasks/'+identity):json('/workspace/tasks/'+identity));checkEntry();if(sequence!==taskReads.current||live.current.task?.id!==previous)return;if(archived?JSON.stringify(workflowNoteSnapshot(live.current))!==JSON.stringify(archived):live.current.dirty)throw Error('读取任务期间又有新输入，原说明已保留，尚未切换任务。');
  if(graphGuard.current&&!await graphGuard.current())throw Error('读取任务期间新增的人稿尚未保存在本机，未切换任务。');checkEntry();
  const step=value.workflow_runtime.current_step_id;let cached,recoveries;try{cached=JSON.parse(localStorage.getItem(noteKey(identity))||'null');recoveries=readWorkflowNoteRecovery(localStorage,noteRecoveryKey(identity),noteRecoveryScope(identity));if(cached?.pending&&typeof cached.note!=='string')throw Error('原说明内容无法核对');}catch(e){throw Error('本机说明恢复记录无法读取，原记录保留：'+e.message);}
  if(cached?.pending&&cached.step_id!==step){const old={step_id:cached.step_id,note:cached.note,branch:typeof cached.branch==='string'?cached.branch:cached.action?.branch==null?'':cached.action.branch?'yes':'no',override:cached.override||cached.action?.override_reason||'',verdict:cached.verdict||cached.action?.perception_decision||'',pending:true,...(cached.action?{action:cached.action}:{})};recoveries=archiveNote(identity,old);}
  const draft=value.workflow_runtime.drafts[step],restore=!!(cached?.pending&&cached.step_id===step),next={task:value,note:restore?cached.note:draft?.note||'',branch:restore?cached.branch??(cached.action?.branch==null?'':cached.action.branch?'yes':'no'):draft?.branch==null?'':draft.branch?'yes':'no',override:restore?cached.override||cached.action?.override_reason||'':draft?.override_reason||'',verdict:restore?cached.verdict||cached.action?.perception_decision||'':draft?.perception_decision||'',dirty:restore,pendingAction:restore?cached.action||null:null};
  checkEntry();if(previous!==identity)setVideoLinkedTask(null);live.current=next;setTask(value);setNote(next.note);setBranch(next.branch);setOverride(next.override);setVerdict(next.verdict);setDirty(next.dirty);setPendingAction(next.pendingAction);setRecovered(recoveries.drafts.length?{drafts:recoveries.drafts}:null);setCancelOpen(false);setPermissionIssue(null);setSwitchTarget(null);if(restore)setNotice('已恢复本机处理说明；尚未核实服务器已保存，请保存或核对原提交。');else if(archived)setNotice('原任务说明和原提交已独立保留在本机，尚未认定服务器保存；已切换任务，返回后可继续恢复。');showTaskLocation(identity);setTaskMinimized(false);
  }finally{if(taskNavigation.current?.sequence===sequence)taskNavigation.current=null;}
 }
 function restoreArchivedNote(draft){
  const current=live.current;if(!current.task||draft.step_id!==current.task.workflow_runtime.current_step_id)throw Error('原说明属于另一流程步骤，仅保留回看，不能填入当前步骤。');
  if(current.dirty||current.pendingAction)archiveNote(current.task.id,workflowNoteSnapshot(current));
  const cached=JSON.parse(localStorage.getItem(noteKey(current.task.id))||'null');if(cached?.pending)archiveNote(current.task.id,{step_id:cached.step_id,note:cached.note,branch:typeof cached.branch==='string'?cached.branch:cached.action?.branch==null?'':cached.action.branch?'yes':'no',override:cached.override||cached.action?.override_reason||'',verdict:cached.verdict||cached.action?.perception_decision||'',pending:true,...(cached.action?{action:cached.action}:{})});
  const saved={...draft,pending:true},encoded=JSON.stringify(saved);localStorage.setItem(noteKey(current.task.id),encoded);if(localStorage.getItem(noteKey(current.task.id))!==encoded)throw Error('恢复说明未完整读回，尚未替换本页内容。');
  const next={...current,note:draft.note,branch:draft.branch,override:draft.override,verdict:draft.verdict,dirty:true,pendingAction:draft.action||null};live.current=next;setNote(next.note);setBranch(next.branch);setOverride(next.override);setVerdict(next.verdict);setDirty(true);setPendingAction(next.pendingAction);setNotice('本机归档说明已恢复，尚未认定服务器保存；原提交仍须按原编号核对。');
 }
 async function refreshCurrentTask(identity,reloadList=true){
  if(live.current.task?.id!==identity||taskNavigation.current&&taskNavigation.current.identity!==identity)return;const sequence=taskReads.current,value=await (live.current.task.dual_handoff?dualJSON('/workspace/tasks/'+identity):json('/workspace/tasks/'+identity));if(sequence!==taskReads.current||taskNavigation.current&&taskNavigation.current.identity!==identity)return;const current=live.current;
  if(value.graph_runtime){if(value.version<current.task.version)return;live.current={...current,task:value};setTask(value);if(reloadList)await load();return;}
  const policy=workflowTaskRefreshPolicy(current,value);if(!policy.apply)return;
  if(policy.archive){archiveNote(identity,workflowNoteSnapshot(current));setNotice('原流程步骤已有变化，旧步骤说明和原提交已在本机独立保留，可在下方回看；不会写入新的步骤。');}
  const remoteConflict=workflowRemoteDraftChanged(current,value)?{version:value.version,draft:value.workflow_runtime.drafts?.[value.workflow_runtime.current_step_id]||{}}:policy.replaceDraft?null:current.task.manual_draft_conflict;const displayed=remoteConflict?{...value,manual_draft_conflict:remoteConflict}:value;
  const next={...current,task:displayed};if(policy.replaceDraft){const draft=value.workflow_runtime.drafts[value.workflow_runtime.current_step_id];Object.assign(next,{note:draft?.note||'',branch:draft?.branch==null?'':draft.branch?'yes':'no',override:draft?.override_reason||'',verdict:draft?.perception_decision||'',dirty:false,pendingAction:null});setNote(next.note);setBranch(next.branch);setOverride(next.override);setVerdict(next.verdict);setDirty(false);setPendingAction(null);}
  live.current=next;setTask(displayed);if(value.permissions)setPermissionIssue(null);if(reloadList)await load();
 }
 async function dualJSON(path,options,beforeSend){const original=dualIdentityKey,send=scopedPreparationRequester(account,json),check=()=>{if(dualIdentity.current!==original)throw Error('账号、工作区或实例已变化，原任务输入保留。');};const identity=async()=>{check();const me=await send('/me');check();if(me.user_id!==account.user_id||me.workspace_id!==account.workspace_id||me.role!==account.role)throw Error('会话身份或权限已变化，未采用原任务响应。');};await identity();beforeSend?.();const value=await send(path,options);check();if(!options?.method||options.method==='GET')await identity();check();return value;}
 async function saveNote(){
  const sent=live.current;let sentCache=null;try{if(sent?.task)sentCache=localStorage.getItem(noteKey(sent.task.id));}catch{}if(sent?.task?.manual_draft_conflict)throw Error('服务器说明已有新稿，请先对照核对；本页人稿保留');if(sent?.pendingAction)throw Error('上一结果提交尚待核对，请先重试原提交，原说明与请求保留。');if(!sent?.task||!sent.dirty)return sent?.task;
  const value=await (sent.task.dual_handoff?dualJSON:json)('/workspace/tasks/'+sent.task.id+'/note',{method:'PUT',body:JSON.stringify({version:sent.task.version,step_id:sent.task.workflow_runtime.current_step_id,note:sent.note,branch:sent.branch===''?null:sent.branch==='yes',override_reason:sent.override,perception_decision:sent.task.dual_handoff&&dualTaskSlot(sent.task)==='response'?null:sent.verdict||null})}),current=live.current;
  if(current.task?.id!==sent.task.id||current.task.workflow_runtime.current_step_id!==sent.task.workflow_runtime.current_step_id)return value;
  if(current.task.version>value.version||current.task.manual_draft_conflict)throw Error('保存回执早于当前任务状态或存在服务器新稿；本页说明和原恢复记录保留，请核对后再继续。');
  const updated={...current.task,...value},acknowledged=workflowNoteSnapshotMatches(sent,current);
  live.current={...current,task:updated,dirty:!acknowledged};setTask(updated);setDirty(!acknowledged);
  if(acknowledged){try{if(workflowNoteCacheMatchesSent(sentCache,localStorage.getItem(noteKey(value.id))))localStorage.removeItem(noteKey(value.id));}catch{}setNotice('处理说明已保存到服务器。');}else setNotice('已保存发送时的说明；此后输入仍在本页及恢复记录中，请继续保存最新内容。');if(sent.task.dual_handoff){try{await refreshCurrentTask(value.id,false);}catch(e){setDualProof(null);setError('处理说明已保存，但任务详情暂未刷新：'+e.message+' 请重新读取任务；不会重发说明。');}}return sent.task.dual_handoff&&live.current.task?.id===value.id?live.current.task:updated;
 }
 async function recoverPreviousCompletion(draft){if(!draft.action)return;await act(async()=>{const identity=live.current.task?.id;if(!identity)throw Error('请先读取原任务');await json('/workspace/tasks/'+identity+'/complete-step',{method:'POST',body:JSON.stringify(draft.action)});await refreshCurrentTask(identity);setNotice('原步骤提交已按原编号核对，旧说明和原提交记录仍保留；没有改写新步骤。');});}
 const catalog=release?.snapshot.object_types||[],objectType=catalog.find(x=>x.key===type),canRun=instance?.status==='partially_active'&&!objectReadIssue;
 const selectionIssues=taskObjectSelectionIssues(objects,selectedObjects,release?.id);
 const perceptionObjects=objects.map(object=>({...object,name:taskObjectState(object,release?.id).label}));
 const currentGoalTools=goalToolOptions?.scopeKey===goalToolsKey?goalToolOptions:{tools:[],error:release?.id&&business?'正在读取当前业务已固定工具，请稍后核对':'请先选择业务版本',query_tools:[],query_tools_error:'本业务查询方式尚未核实，请稍后刷新'};
 const goalMetadata=taskGoalMetadata(catalog,objects.filter(o=>selectedObjects.includes(o.id)&&taskObjectState(o,release?.id).usable),{tools:currentGoalTools.tools,goal_tools_error:currentGoalTools.error,query_tools:currentGoalTools.query_tools,query_tools_error:currentGoalTools.query_tools_error,package_id:release?.package_id,relation_types:currentGoalTools.relation_types,relation_types_error:currentGoalTools.relation_types_error,entities:currentGoalTools.entities,entities_truncated:currentGoalTools.entities_truncated});
 async function downloadOriginal(identity){await act(async()=>{const file=await remoteURL(identity);try{const link=document.createElement('a');link.href=file.url;link.download=file.name;link.click();setNotice('已核对原件摘要并交给浏览器下载。');}finally{setTimeout(()=>URL.revokeObjectURL(file.url),60000);}});}
  function objectScopeCheck(){if(originalFormScope.current!==dualIdentityKey||dualIdentity.current!==dualIdentityKey)throw Error('账号或工作区已变化，原对象输入保留，请重新打开原工作区。');}
  function objectLocks(){objectScopeCheck();const locks=globalThis.navigator?.locks;if(!locks?.request)throw Error('当前浏览器缺少多窗口保存保护，输入保留，未提交。');return locks;}
  async function objectJSON(path,options){const value=await dualJSON(path,options);objectScopeCheck();const me=await scopedPreparationRequester(account,json)('/me');objectScopeCheck();if(me.user_id!==account.user_id||me.workspace_id!==account.workspace_id||me.role!==account.role)throw Error('当前登录或权限已变化，原对象输入与请求保留，未采用返回结果。');return value;}
  function objectDraftIssue(row){if(row.form.objectAction)return '';const definition=catalog.find(item=>item.key===row.form.type);if(row.release_id&&row.release_id!==release?.id)return '这份原稿属于其他发布版本；原字段仍可查看，不能自动套用当前定义。';if(!definition)return '原对象类型不在当前定义中；原字段保留，不能替换为另一类型。';if(Object.keys(row.form.attributes).some(key=>!definition.fields.some(field=>field.key===key)))return '原稿含当前类型未登记的字段；完整内容保留，不能静默丢弃后恢复。';return '';}
  async function showObjectInputDrafts(more=false){await act(async()=>{await objectJSON('/me');const page=enumerateObjectInputDrafts(localStorage,formKey,objectScope,{offset:more?(objectDrafts?.next_offset??0):0});objectScopeCheck();setObjectDrafts(previous=>more&&previous?{items:[...previous.items,...page.items.filter(item=>!previous.items.some(old=>old.key===item.key))],next_offset:page.next_offset,problem_count:previous.problem_count+page.problem_count}:page);});}
  async function restoreObjectInputDraft(candidate){await act(async()=>objectLocks().request(formKey+':object-create',{mode:'exclusive'},async()=>{
   objectLocks();await objectJSON('/me');objectLocks();
   const cached=readTaskForm(localStorage,formKey);if(objectAction||cached.objectAction||readObjectRequest(localStorage,formKey,objectScope))throw Error('原对象登记仍待核对；先核对或停止原编号，不能用另一份草稿替换。');
   const row=readObjectInputDraftCandidate(localStorage,formKey,objectScope,candidate),issue=objectDraftIssue(row);if(issue)throw Error(issue);
   preserveObjectInputDraft(localStorage,formKey,objectScope,taskDraftOwner.current,release?.id||'',creationForm());
   const form={...creationForm(),...row.form,showObject:true};if(row.form.objectAction?.schema==='object-create-request-v132')persistObjectRequest(localStorage,formKey,objectScope,row.form.objectAction);
   saveTaskForm(localStorage,formKey,form);if(objectInputFormJSON(readTaskForm(localStorage,formKey),objectScope)!==objectInputFormJSON(form,objectScope))throw Error('恢复的对象原稿尚未完整读回，当前输入保留，请重试。');
   objectScopeCheck();setType(form.type);setAttributes(form.attributes);setReference(form.reference);setShowObject(true);revealArea(objectArea);setObjectAction(form.objectAction);setObjectLookup(null);setObjectRecoveryIssue('');setNotice(form.objectAction?'已恢复原字段及原登记编号；请核对原结果，不会自动发送。':'已恢复原始字段输入；请逐项核对当前字段和单位，尚未登记对象。');
  }));}
  function finishObjectRequest(action,receipt){
   settleObjectRequest(localStorage,formKey,objectScope,action,receipt);
   const raw=localStorage.getItem(formKey);let cached={};try{cached=raw?JSON.parse(raw):{};}catch{const backup=formKey+':object-original-form:'+crypto.randomUUID();localStorage.setItem(backup,raw);if(localStorage.getItem(backup)!==raw)throw Error('原本机表单尚未可靠保留，请继续核对原登记。');}
   if(cached.objectAction&&objectRequestJSON(cached.objectAction,objectScope)===objectRequestJSON(action,objectScope)){
    const backup=formKey+':object-form-completed:'+objectRequestBody(action).request_id;localStorage.setItem(backup,raw);if(localStorage.getItem(backup)!==raw)throw Error('原输入尚未可靠保留，请重新核对登记。');saveTaskForm(localStorage,formKey,{...cached,objectAction:null});
   }
   setObjectAction(null);setObjectLookup(null);
   if(receipt.found){setObjects(o=>[receipt.object,...o.filter(x=>x.id!==receipt.object.id)]);setShowObject(false);setAttributes({});setReference('');setNotice('原对象登记已从服务器读回。当前对象资料和来源观测时间可继续核对。');}
   else setNotice('原登记已停止，迟到的原请求也不会建立对象；输入仍保留，请修改后另行保存。');
  }
  async function addObject(resend=false){await act(async()=>objectLocks().request(formKey+':object-create',{mode:'exclusive'},async()=>{
   objectLocks();await objectJSON('/me');objectLocks();
   const pending=readObjectRequest(localStorage,formKey,objectScope);let action=objectAction||pending;
   if(pending&&action&&objectRequestJSON(pending,objectScope)!==objectRequestJSON(action,objectScope)){setObjectRecoveryIssue('本页与另一窗口的原登记不同，请先读取已保存的原登记。');throw Error('本页与另一窗口的原登记不同，均已保留，请先读取原登记。');}
   const recovering=!!action;
   if(!action){if(objectRecoveryIssue||initial.current.invalid)throw Error('本机原输入尚未核对，未另建请求；请先读取并保留原登记。');if(objectReadIssue)throw Error('当前对象不可用于新登记：'+objectReadIssue);action=prepareObjectRequest({release_id:release.id,object_type:type,attributes:buildObjectAttributes(objectType,attributes),reference,request_id:crypto.randomUUID()},objectScope);}
   if(action.schema==='object-create-request-v132')persistObjectRequest(localStorage,formKey,objectScope,action);
   if(!initial.current.invalid)saveTaskForm(localStorage,formKey,{...creationForm(),objectAction:action});setObjectAction(action);
   const known=await lookupObjectRequest(objectJSON,objectScope,action);setObjectLookup(known);
   if(known.found||known.retirement)return finishObjectRequest(action,known);
   if(recovering&&!resend){setNotice('尚未查到原登记结果。原内容和编号保留，请明确重试或停止原登记。');return;}
   if(objectReadIssue)throw Error('当前执行条件尚未核对，原请求保留：'+objectReadIssue);
   await objectJSON('/instances/'+instanceId+'/objects',{method:'POST',body:objectRequestJSON(action,objectScope)});
   const saved=await lookupObjectRequest(objectJSON,objectScope,action);if(!saved.found)throw Error('登记尚未从服务器读回，原请求保留，请只核对原编号。');finishObjectRequest(action,saved);
  }));}
  async function stopObjectRequest(){await act(async()=>objectLocks().request(formKey+':object-create',{mode:'exclusive'},async()=>{objectLocks();if(!objectAction)throw Error('请先读取原登记');const saved=await retireObjectRequest(objectJSON,objectScope,objectAction,'保留原字段输入，停止此登记后重新核对');finishObjectRequest(objectAction,saved);}));}
  function recoverObjectRequest(){try{if(originalFormScope.current!==dualIdentityKey)throw Error('账号或工作区已变化，原输入保留。');const pending=readObjectRequest(localStorage,formKey,objectScope);if(!pending)throw Error('未读到另一份原对象请求，本页原登记仍保留。');const backup=formKey+':object-form-history:'+crypto.randomUUID(),raw=JSON.stringify(creationForm());localStorage.setItem(backup,raw);if(localStorage.getItem(backup)!==raw)throw Error('本页原稿未能可靠保留，尚未切换');const saved=localStorage.getItem(formKey);if(saved!==null){localStorage.setItem(backup+':original',saved);if(localStorage.getItem(backup+':original')!==saved)throw Error('原本机表单未能可靠保留，尚未切换');}setObjectAction(pending);setObjectRecoveryIssue('');setObjectLookup(null);setNotice('本页原稿已独立保留，已读取原登记；请核对服务器结果，不会自动发送。');}catch(e){setError(e.message);}}
 function creationForm(){return {type,attributes,reference,showObject,showTask,business,title,selectedObjects,selectedImages,selectedAudio,selectedSounds,selectedScenes,comparisonScenes,comparisonConfirmed,...(pixelPairDraft?{pixelPairDraft}:{}),goalForm,graphInputDraft,videoHandoff,creationStatus,creationAction:creationAction?JSON.parse(taskCreationJSON(creationAction)):null,objectAction};}
 taskFormFlush.current=()=>{
  if(originalFormScope.current!==dualIdentityKey)throw Error('账号或工作区已变化，原输入保留；请重新打开对应工作区。');
  if(initial.current.invalid)throw Error('业务表单恢复记录无法核对，原记录保留，请勿离开。');
  const form=creationForm();preserveTaskFormJournal(localStorage,formKey,form,graphInputScope,taskDraftOwner.current);preserveTaskInputDraft(localStorage,formKey,form,taskDraftOwner.current);saveTaskForm(localStorage,formKey,form);return true;
 };
 function changeGraphInputs(next){
  setGraphInputDraft(next);
  try{const form={...creationForm(),graphInputDraft:next};preserveTaskFormJournal(localStorage,formKey,form,graphInputScope,taskDraftOwner.current);preserveTaskInputDraft(localStorage,formKey,form,taskDraftOwner.current);saveTaskForm(localStorage,formKey,form);setGraphDraftSafe(true);}catch(e){setGraphDraftSafe(false);setError('业务输入尚未可靠保存在本机，请勿离开。输入仍在本页。'+e.message);}
 }
 function resetGraphInputs(){
  if(creationAction)throw Error('请先核对原发起请求，原输入保留。');
  preserveTaskInputDraft(localStorage,formKey,creationForm());
  changeGraphInputs(createTaskInputDraft(graphInputMetadata,graphInputScope,{typedNumbers:true}));
 }
 function changePixelPair(next){if(creationAction||originalFormScope.current!==dualIdentityKey)throw Error('账号、实例或原任务请求已变化，图像选择保留。');setPixelPairDraft(next);try{const form={...creationForm(),pixelPairDraft:next};preserveTaskFormJournal(localStorage,formKey,form,graphInputScope,taskDraftOwner.current);preserveTaskInputDraft(localStorage,formKey,form,taskDraftOwner.current);saveTaskForm(localStorage,formKey,form);setGraphDraftSafe(true);return true;}catch(e){setGraphDraftSafe(false);setError('本次图像选择尚未完整暂存，请保留本页并重试保存。'+e.message);return false;}}
 const soundSelectionIntent=useRef(0);
 async function chooseTaskBusiness(id){const intent=++soundSelectionIntent.current,scope=dualIdentity.current;try{for(const guard of [pixelInputGuard,soundInputGuard])if(guard.current&&!await guard.current())throw Error('本次原件或上传记录尚未可靠保留，请先在资料输入区核对。');if(intent!==soundSelectionIntent.current||scope!==dualIdentity.current)return;setBusiness(id);}catch(e){setError(e.message);}}
 async function toggleTaskForm(){const target=!showTask,scope=dualIdentity.current;try{if(showTask)for(const guard of [pixelInputGuard,soundInputGuard])if(guard.current&&!await guard.current())throw Error('本次原件或上传记录尚未可靠保留，请先核对后再关闭。');if(scope===dualIdentity.current)setShowTask(target);}catch(e){setError(e.message);}}
 function showTaskFormHistory(){try{setTaskFormHistory(readTaskFormJournals(localStorage,formKey,graphInputScope));}catch(e){setError('本机任务草稿未能读回，原记录保留：'+e.message);}}
 function restoreTaskFormHistory(row){try{
  if(creationAction||readTaskCreation(localStorage,formKey))throw Error('请先读取并核对原发起请求，其他输入仍在本机独立保留。');
  if(row.scope.release_id!==release?.id)throw Error('这份草稿属于其他发布版本，原稿保留，不能直接发起新任务。');
  preserveTaskFormJournal(localStorage,formKey,creationForm(),graphInputScope,taskDraftOwner.current);
  const taskFields=Object.fromEntries(['business','title','selectedObjects','selectedImages','selectedAudio','selectedSounds','selectedScenes','comparisonScenes','comparisonConfirmed','pixelPairDraft','goalForm','graphInputDraft','videoHandoff'].filter(key=>Object.hasOwn(row.form,key)).map(key=>[key,row.form[key]]));const form={...creationForm(),...taskFields,creationAction:null,creationStatus:null};saveTaskForm(localStorage,formKey,form);
  applyTaskForm(form);setNotice('已恢复这份任务草稿。请核对业务输入与对象选择，尚未发起任务。');
 }catch(e){setError(e.message);}}
 function applyTaskForm(form){setBusiness(form.business);setTitle(form.title);setSelectedObjects(form.selectedObjects||[]);setSelectedImages(form.selectedImages||[]);setSelectedAudio(form.selectedAudio||[]);setSelectedSounds(form.selectedSounds||[]);setSelectedScenes(form.selectedScenes||[]);setComparisonScenes(form.comparisonScenes||[]);setComparisonConfirmed(!!form.comparisonConfirmed);setPixelPairDraft(form.pixelPairDraft||null);setGoalForm(form.goalForm||{...defaultNativeGoal(),enabled:true});setGraphInputDraft(form.graphInputDraft||null);setVideoHandoff(form.videoHandoff||null);setCreationAction(form.creationAction||null);setCreationStatus(form.creationStatus||null);setShowTask(true);setGraphDraftSafe(true);}
 async function prepareVideoTask(){await act(async()=>{
  const source=live.current.task,scope=dualIdentity.current;if(!source?.video_workflow_inbox)throw Error('请先打开原视频线索。');
  if(creationAction||readTaskCreation(localStorage,formKey))throw Error('请先核对上次任务请求；现有输入和原编号保留。');
  const context=await dualJSON('/workspace/tasks/'+encodeURIComponent(source.id)+'/video-handoff-context');
  if(scope!==dualIdentity.current||live.current.task?.id!==source.id)throw Error('账号或所选线索已变化，请重新核对。');
  if(context.schema!=='video-workflow-context-v347'||context.source_task_id!==source.id||context.instance_id!==instanceId||!Number.isSafeInteger(context.source_task_version)||!(/^[a-f0-9]{64}$/.test(context.basis_hash))||context.physical_state_verified!==false)throw Error('原视频线索的交接依据不完整，请保留记录并重试。');
  if(context.linked_task_id){setVideoLinkedTask(context.linked_task_id);setNotice('这条视频线索已有业务任务，可以打开已保存的任务。');return;}
  if(!release||context.release_id!==release.id)throw Error('线索所属业务版本不是当前启用版本；原画面保留，请核对实例配置。');
  const selection={source_task_id:source.id,source_task_version:context.source_task_version,basis_hash:context.basis_hash,release_id:context.release_id,business_id:context.business_id,entity_id:context.entity_id};
  preserveTaskFormJournal(localStorage,formKey,creationForm(),graphInputScope,crypto.randomUUID());
  const form={...creationForm(),business:context.business_id,title:source.title,selectedObjects:[context.entity_id],selectedImages:[],selectedAudio:[],selectedSounds:[],selectedScenes:[],comparisonScenes:[],comparisonConfirmed:false,pixelPairDraft:null,graphInputDraft:null,videoHandoff:selection,creationAction:null,creationStatus:null,showTask:true};
  saveTaskForm(localStorage,formKey,form);applyTaskForm(form);setLegacyTasksOpen(true);setVideoLinkedTask(null);
  setNotice('已保留原任务草稿，并将视频线索带入业务任务。请填写业务所需输入；正式发起仍按配置逐级审批。');
 });}
 function showInputHistory(){try{setInputHistory(readTaskInputHistory(localStorage,formKey,graphInputScope));}catch(e){setError('保留输入尚未读到，原记录保留：'+e.message);}}
 function restoreInputHistory(row){try{
  if(creationAction)throw Error('请先核对原发起请求，原输入保留。');
   checkedTaskInputDraft(row.draft,graphInputMetadata,graphInputScope,{typedNumbers:true});preserveTaskInputDraft(localStorage,formKey,creationForm());
  const form={...creationForm(),title:row.title,selectedObjects:row.selectedObjects,graphInputDraft:row.draft};
  preserveTaskInputDraft(localStorage,formKey,form);saveTaskForm(localStorage,formKey,form);
  setTitle(row.title);setSelectedObjects(row.selectedObjects);setGraphInputDraft(row.draft);setGraphDraftSafe(true);setNotice('已恢复这份业务输入与对象选择；请核对当前对象是否仍可用，尚未发起任务。');
 }catch(e){setError(e.message);}}
 async function addTask(resend=false){await act(async()=>{
  if(originalFormScope.current!==dualIdentityKey||initial.current.invalid)throw Error('原任务草稿与账号范围需核对，请保留原记录');
  const locks=globalThis.navigator?.locks;if(!locks?.request)throw Error('当前浏览器缺少多窗口保存保护，原输入保留，尚未提交。');
  return locks.request(formKey+':task-create',{mode:'exclusive'},async()=>{
   if(originalFormScope.current!==dualIdentityKey||dualIdentity.current!==dualIdentityKey)throw Error('账号、工作区或实例已变化，原任务输入保留。');
   let payload=creationAction,exact;
   if(payload){
     let cached=readTaskCreation(localStorage,formKey);
     if(!cached){const me=await dualJSON('/me');if(!['admin','operator'].includes(me.role)||originalFormScope.current!==dualIdentityKey||dualIdentity.current!==dualIdentityKey)throw Error('账号、权限或实例已变化，旧表单原请求保留。');cached=migrateLegacyTaskCreation(localStorage,formKey,payload);}
     if(taskCreationJSON(cached.payload)!==taskCreationJSON(payload))throw Error('另一窗口的原发起请求已变化，请保留当前记录后重新核对。');
    const known=await lookupTaskCreation(dualJSON,{instance_id:instanceId,actor_id:account.user_id},payload);
    if(known.found)return finishCreatedTask(known,payload);
    if(known.retirement)return finishRetiredTask(known.retirement,payload);
    setCreationStatus(old=>({...old,notFound:true}));
    if(!resend){setNotice('尚未查到原发起请求；原编号和内容保留，不会自动重发。');return;}
   }else{
    if(soundInputGuard.current&&!await soundInputGuard.current())throw Error('原音上传或保存仍待核对，请保留当前输入后重试。');
    if(soundRequired&&(!Array.isArray(selectedSounds)||selectedSounds.length!==1))throw Error('请选择一项已保存的原音进行环境声音分析。');
    if(soundRequired&&selectedObjects.length!==1)throw Error('声音任务请选择一个主要对象，整段原音不自动归属于多个对象。');
    if(objectReadIssue)throw Error('当前对象不可用于新任务：'+objectReadIssue);
    assertTaskObjectSelection(objects,selectedObjects,release?.id);
    if(!graphDraftSafe)throw Error('业务输入尚未可靠保存，请保留本页后重试。');
    const goalSpec=goalForm.enabled?buildNativeGoal({...goalForm,purpose:goalForm.purpose.trim()||title},goalMetadata,{typedNumbers:true}):null;
    const graphFields=needsGraphInputs?{graph_inputs:buildTaskGraphInputs(graphInputMetadata,graphInputScope,graphInputDraft,selectedObjects,{typedNumbers:true,monitorPolicyRole:account.role,monitorPolicyOptions:monitorPolicyOptions.current})}:{};
    if(pixelInputGuard.current&&(!await pixelInputGuard.current()||pixelInputGuard.current.canSubmit&&!pixelInputGuard.current.canSubmit()))throw Error('本次图像选择或原上传尚待核对，请先完成保存与原上传核对，再发起新任务。');
    let pixelFields={};if(pixelCandidate){const pinned=pixelFormPin,params=new URLSearchParams({release_id:release.id,business_id:business}),current=checkedTaskPixelOptions(await dualJSON('/workspace/instances/'+instanceId+'/pixel-change/task-options?'+params),pixelContext);if(originalFormScope.current!==dualIdentityKey||currentPixelForm.current!==pinned)throw Error('读取输入要求期间业务、对象或图像选择有新修改，原稿保留，请重新核对。');pixelFields=taskPixelPairFields(current.pixel_pair_required,pixelPairDraft,pixelContext,selectedObjects,selectedImages,current.legacy_images_allowed);}
    if(videoHandoff&&(videoHandoff.release_id!==release.id||videoHandoff.business_id!==business||selectedObjects.length!==1||selectedObjects[0]!==videoHandoff.entity_id))throw Error('视频线索固定了原业务、对象和版本；请恢复原选择，或先解除线索关联。');
    const videoFields=videoHandoff?{video_handoff:{source_task_id:videoHandoff.source_task_id,source_task_version:videoHandoff.source_task_version,basis_hash:videoHandoff.basis_hash}}:{};
    payload={release_id:release.id,business_id:business,entity_ids:selectedObjects,image_ids:selectedImages,scene_ids:selectedScenes,...comparisonFields(comparisonRequired,comparisonScenes,comparisonConfirmed),...audioFields(audioRequired,selectedAudio),...(soundRequired?{sound_ids:[...selectedSounds]}:{}),...pixelFields,...videoFields,...(goalSpec?{goal_spec:goalSpec}:{}),...graphFields,title,request_id:crypto.randomUUID()};
    const cached=JSON.parse(localStorage.getItem(formKey)||'null');if(cached?.creationAction)throw Error('另一窗口已保存原发起请求，请先核对，未另建请求。');
   }
   exact=persistTaskCreation(localStorage,formKey,{...creationForm(),creationStatus:null},payload,{typedNumbers:true});setCreationAction(payload);setCreationStatus(null);
   try{await dualJSON('/workspace/instances/'+instanceId+'/tasks',{method:'POST',body:exact});}
   catch(error){if([400,409,422].includes(error.status)){const status={rejected:true,message:error.message};persistTaskCreation(localStorage,formKey,{...creationForm(),creationStatus:status},payload,{typedNumbers:true});setCreationStatus(status);}throw error;}
   const saved=await lookupTaskCreation(dualJSON,{instance_id:instanceId,actor_id:account.user_id},payload);
   if(!saved.found)throw Error('服务器尚未读回原发起回执，原请求保留，请只核对原编号。');
   return finishCreatedTask(saved,payload);
  });
 });}
 function recoverLocalCreation(){try{
  const pending=readTaskCreation(localStorage,formKey),saved=readTaskForm(localStorage,formKey);if(!pending&&!saved.business)throw Error('本机尚无可恢复的任务草稿；当前输入保留。');
  const retained=JSON.stringify({...creationForm(),creationAction:creationAction?JSON.parse(taskCreationJSON(creationAction)):null}),key=formKey+':task-form-history:'+crypto.randomUUID();localStorage.setItem(key,retained);if(localStorage.getItem(key)!==retained)throw Error('本页输入未可靠保留，尚未切换。');
  preserveTaskInputDraft(localStorage,formKey,creationForm());const form=readTaskForm(localStorage,formKey);
  applyTaskForm(form);setError('');setNotice(pending?'本页业务输入已保留；已读入原发起请求，请核对服务器回执。':'本页业务输入已保留；已读入当前保存的任务草稿，尚未发起新任务。');
 }catch(e){setError(e.message);}}
 async function stopOriginalCreation(){await act(async()=>{
  const locks=globalThis.navigator?.locks;if(!locks?.request)throw Error('当前浏览器缺少多窗口保存保护，原输入保留。');
  return locks.request(formKey+':task-create',{mode:'exclusive'},async()=>{
   const pending=readTaskCreation(localStorage,formKey),payload=creationAction;if(!payload||pending&&taskCreationJSON(pending.payload)!==taskCreationJSON(payload))throw Error('原请求已变化，请重新读取本机原发起请求。');
   const reason='保留原任务输入，停止原请求后重新填写',key=formKey+':task-create-retire:'+payload.request_id,exact=embedRequestJSON({reason},'original',taskCreationJSON(payload)),old=localStorage.getItem(key);if(old!==null&&old!==exact)throw Error('原停止请求已有不同内容，原输入保留。');localStorage.setItem(key,exact);if(localStorage.getItem(key)!==exact)throw Error('停止请求未可靠保留，尚未发送。');
   const saved=await retireTaskCreation(dualJSON,{instance_id:instanceId,actor_id:account.user_id},payload,reason);return finishRetiredTask(saved,payload);
  });
 });}
 function finishRetiredTask(saved,payload){
  const key=formKey+':creation-retirement:'+payload.request_id,exact=JSON.stringify(saved);localStorage.setItem(key,exact);if(localStorage.getItem(key)!==exact)throw Error('停止回执尚未可靠保留，请核对原请求。');
  completeTaskCreation(localStorage,formKey,{...creationForm(),creationStatus:null},payload);setCreationAction(null);setCreationStatus(null);setNotice('原请求已停止并保留，迟到的原请求也不能建立任务。原输入已解锁，请修改后重新保存。');
 }
 async function finishCreatedTask(saved,payload){
  const value=await dualJSON('/workspace/tasks/'+encodeURIComponent(saved.request.task_id));
  if(value.id!==saved.request.task_id||value.creation_request_id!==payload.request_id||value.creation_hash!==saved.request.creation_hash||value.instance_release_id!==payload.release_id||value.business_id!==payload.business_id)throw Error('任务读回与原发起回执不一致，原请求保留。');
  if(goalForm.queryFirst)preserveQuerySeed(localStorage,account,value.id,goalForm);
  setTasks(t=>[value,...t.filter(x=>x.id!==value.id)]);await choose(value.id);
  if(live.current.task?.id!==value.id)throw Error('原任务已保存但尚未读入本页，原发起请求保留。');
  const history=formKey+':creation-history:'+payload.request_id,original=taskCreationJSON(payload),record=JSON.stringify({payload:JSON.parse(original),exact_body:original,request:saved.request});const prior=localStorage.getItem(history);if(prior!==null&&prior!==record){const old=JSON.parse(prior);if((old.exact_body!==undefined?old.exact_body!==original:JSON.stringify(old.payload)!==original)||JSON.stringify(old.request)!==JSON.stringify(saved.request))throw Error('原发起历史已保留不同回执，请继续核对原请求。');}const retained=prior??record;localStorage.setItem(history,retained);if(localStorage.getItem(history)!==retained)throw Error('原发起历史尚未可靠保留，请继续核对原请求。');
  completeTaskCreation(localStorage,formKey,{...creationForm(),...(pixelPairDraft?{pixelPairDraft:null}:{}),creationStatus:null,showTask:false,selectedObjects:[],selectedImages:[],selectedScenes:[],selectedAudio:[],selectedSounds:[],comparisonScenes:[],comparisonConfirmed:false,title:'',graphInputDraft:null,videoHandoff:null,goalForm:{...defaultNativeGoal(),enabled:true}},payload);
  setCreationAction(null);setCreationStatus(null);setShowTask(false);setSelectedObjects([]);setSelectedImages([]);setSelectedScenes([]);setSelectedAudio([]);setSelectedSounds([]);setComparisonScenes([]);setComparisonConfirmed(false);setPixelPairDraft(null);setGraphInputDraft(null);setVideoHandoff(null);setTitle('');setGoalForm({...defaultNativeGoal(),enabled:true});setNotice(value.goal_spec?'任务和原业务目标已保存，后续执行受目标约束。':'任务流程已保存并固定当前实例版本。');
 }

 async function finish(retry=false){await act(async()=>{
  const current=retry?task:await saveNote();if(!retry)requireFreshCompletion();if(!retry&&(live.current.task?.id!==current.id||live.current.task.workflow_runtime.current_step_id!==current.workflow_runtime.current_step_id||live.current.task.manual_draft_conflict||live.current.dirty))throw Error('保存期间处理说明或服务器状态已有变化，请先核对保留的人稿再继续流程。');
  const payload=retry?pendingAction:{version:current.version,step_id:current.workflow_runtime.current_step_id,note:live.current.note,branch:live.current.branch===''?null:live.current.branch==='yes',override_reason:live.current.override,perception_decision:current.dual_handoff&&dualTaskSlot(current)==='response'?null:live.current.verdict||null,request_id:crypto.randomUUID()};if(!payload)throw Error('没有待重试的处理请求。');
  if(!retry&&current.dual_handoff&&dualTaskSlot(current)==='response'&&!current.dual_handoff_view?.slots.response.ack)throw Error('请先明确接收人工响应待办；处理说明仍可独立保存，核验任务无需等待。');
  const identity=current.id,encoded=JSON.stringify({step_id:payload.step_id,note:payload.note,pending:true,action:payload});
  const cachedRaw=localStorage.getItem(noteKey(identity)),cached=cachedRaw===null?null:JSON.parse(cachedRaw);if(cachedRaw!==null&&JSON.stringify(cached?.action)!==JSON.stringify(payload))throw Error('另一页面已保留不同说明或原提交，已阻止覆盖；请先核对本机恢复记录。');
  try{localStorage.setItem(noteKey(identity),encoded);if(localStorage.getItem(noteKey(identity))!==encoded)throw Error('readback');}catch{throw Error('无法保存提交恢复记录，请处理浏览器存储空间后重试。');}
  live.current={...live.current,pendingAction:payload};setPendingAction(payload);
  const owns=()=>live.current.task?.id===identity&&live.current.task.workflow_runtime.current_step_id===payload.step_id&&JSON.stringify(live.current.pendingAction)===JSON.stringify(payload);
  const ownsCache=()=>localStorage.getItem(noteKey(identity))===encoded;
  let value;try{if(!retry)requireFreshCompletion();value=await (current.dual_handoff?((path,options)=>dualJSON(path,options,retry?undefined:requireFreshCompletion)):json)('/workspace/tasks/'+identity+'/complete-step',{method:'POST',body:JSON.stringify(payload)});}catch(e){
   try{const saved=await json('/workspace/tasks/'+identity);if(owns()&&ownsCache()&&mayReviseCompletion(e,saved,payload)){
    archiveNote(identity,workflowNoteSnapshot(live.current));const revised=JSON.stringify({step_id:payload.step_id,note:payload.note,branch:payload.branch==null?'':payload.branch?'yes':'no',override:payload.override_reason||'',verdict:payload.perception_decision||'',pending:true});localStorage.setItem(noteKey(identity),revised);if(localStorage.getItem(noteKey(identity))!==revised)throw Error('readback');
    live.current={...live.current,pendingAction:null,dirty:true};setPendingAction(null);setDirty(true);setNotice('服务器已确认此结果未提交，原请求已独立保留；请修正后重新保存。');
   }}catch{}
   e.task_id=identity;throw e;
  }
  if(!owns()||!ownsCache()||live.current.task.version>value.version)return;
  localStorage.removeItem(noteKey(identity));
  const next={...live.current,task:{...current,...value},note:'',branch:'',override:'',verdict:'',dirty:false,pendingAction:null};live.current=next;setTask(next.task);setPendingAction(null);setDirty(false);setNote('');setBranch('');setOverride('');setVerdict('');if(current.dual_handoff){try{await refreshCurrentTask(identity,false);}catch(e){setDualProof(null);setError('步骤已保存，但任务详情未能刷新：'+e.message+' 请重新读取，不会另建提交。');}}await load();
  if(live.current.task?.id===identity)setNotice(value.status==='workflow_completed'?'流程结果与数据管理回执已保存。':'此步骤结果已保存，任务已到下一步骤。');
 });}
 const taskRole=task?.permissions?.current_actor_role||account.role,dualSlot=dualTaskSlot(task),dualReady=!dualSlot||dualSlot!=='invalid'&&dualProof?.task_id===task?.id&&dualProof.version===task?.version&&dualProof.actor_id===account.user_id&&dualProof.workspace_id===account.workspace_id;
 const taskAccessBlocked=!!(permissionIssue&&permissionIssue.task_id===task?.id),canSaveNote=!taskAccessBlocked&&!task?.manual_draft_conflict&&task?.permissions?.can_save_note!==false&&taskRole!=='viewer'&&dualReady,canComplete=!objectReadIssue&&!taskAccessBlocked&&!task?.manual_draft_conflict&&task?.permissions?.can_complete_step!==false&&taskRole!=='viewer'&&dualReady&&(dualSlot!=='response'||!!task?.dual_handoff_view?.slots.response.ack);
 const taskAccount=task?.permissions?.current_actor_role?{...account,role:task.permissions.current_actor_role}:account;
 function graphTaskSaved(saved){if(dualIdentity.current!==dualIdentityKey||live.current.task?.id!==saved.id||saved.version<live.current.task.version)return false;live.current={...live.current,task:saved};setTask(saved);return true;}
 const currentStep=task?.business?.flow.steps.find(s=>s.id===task.workflow_runtime?.current_step_id),pendingReview=task?.status==='workflow_pending',cancelled=task?.status==='workflow_cancelled',complete=task?.status==='workflow_completed'||cancelled;
 const noHumanStepReason='当前没有可填写的人工步骤',normalTerminal=complete&&['admin','operator'].includes(taskRole)&&!taskAccessBlocked&&!task?.manual_draft_conflict&&!pendingAction&&!task?.permissions?.blocked_reason&&!task?.native_execution_blocked&&task?.permissions?.reason===noHumanStepReason&&task?.permissions?.reasons?.save_note===noHumanStepReason&&task?.permissions?.reasons?.complete_step===noHumanStepReason;
 const imageRequired=release?.snapshot.businesses.find(b=>b.id===business)?.flow.steps.some(s=>s.execution?.adapter==='local_specialist'&&s.execution.bindings?.evidence_ids?.source==='task_image_ids');
 const sceneRequired=release?.snapshot.businesses.find(b=>b.id===business)?.flow.steps.some(s=>s.execution?.adapter==='local_geospatial');
 const soundRequired=release?.snapshot.native_sound_results?.bindings.some(pin=>pin.business_id===business)===true;
 const audioRequired=release?.snapshot.businesses.find(b=>b.id===business)?.flow.steps.some(s=>['local_audio','local_task_segmented_audio'].includes(s.execution?.adapter));
 const audioReceipt=[...(task?.workflow_runtime?.receipts||[])].reverse().find(r=>r.output?.audio_transcription||r.output?.segmented_audio);
 const comparisonRequired=release?.snapshot.businesses.find(b=>b.id===business)?.flow.steps.some(s=>requiresComparison(s.execution?.adapter));
 let pixelPairIssue='';if(pixelCandidate){if(!pixelInputMetadata)pixelPairIssue='当前业务的图像输入要求尚未读回，请在图像输入区重新核对。';else if(pixelInputMetadata.pixel_pair_required)try{taskPixelPairFields(true,pixelPairDraft,pixelContext,selectedObjects,selectedImages,pixelInputMetadata.legacy_images_allowed);}catch(e){pixelPairIssue=e.message;}}
 const pixelInputReady=!pixelCandidate||pixelInputStatus?.scopeKey===pixelInputScopeKey&&pixelInputStatus.value.ready===true;
 const comparisonReceipt=[...(task?.workflow_runtime?.receipts||[])].reverse().find(r=>r.output?.spatial_comparison);
 const spatialReceipt=[...(task?.workflow_runtime?.receipts||[])].reverse().find(r=>r.output?.spatial_segmentation);
 const latestAbilityResult=[...(task?.workflow_runtime?.receipts||[])].reverse().find(r=>'output' in r);
 const ruleHints=latestAbilityResult?.output?.method==='registered_numeric_rules' && Array.isArray(latestAbilityResult.output.anomalies)
  ? [...new Set(latestAbilityResult.output.anomalies.map(a=>a?.severity).filter(label=>typeof label==='string' && label.trim()))] : [];
 const businessHomeScope=useRef(null);
 businessHomeScope.current={key:dualIdentityKey,releaseId:release?.id,ready:questionDirectory.tasks===dualIdentityKey&&!materialIdentityDenied,tasks};
 function openBusinessHomeTask(id,openCheck){
  const expectedRelease=release?.id,owner=workspaceReader.current;
  const check=()=>{
   const current=businessHomeScope.current;
   if(!owner||owner.disposed||workspaceReader.current!==owner||current.key!==dualIdentityKey||!current.ready||current.releaseId!==expectedRelease||
      !(openCheck ? openCheck() : current.tasks.some(row=>row.id===id&&row.instance_id===instanceId))){
    throw Error('任务清单已变化，请重新选择。');
   }
  };
  return act(async()=>{check();if(live.current.task?.id===id){resumeTask(id);return;}await choose(id,false,check);});
 }
 if(originalFormScope.current!==dualIdentityKey||materialIdentityDenied)return <main className="business-workspace"><p role="alert">账号、工作区或权限已变化。原账号输入保留在原范围内，请重新打开对应工作区。</p><Btn onClick={onBack}>返回实例配置</Btn></main>;
 return <main className="business-workspace handling-workspace"><div ref={homeHeading} tabIndex={-1} className="page-heading"><div><h1>{instance?.name||'业务工作区'}</h1><p>{instance?.domain} · {loading?'正在读取已保存的实例配置':instance?(canRun?'已启用确认的业务流程':'新任务接收已暂停'):'实例配置尚未读到，请重试'}</p></div><div className="handling-menu">
  <Btn onClick={openOverviewTasks} disabled={!release||loading}>任务与历史</Btn>
  <Btn onClick={()=>revealArea(resourceArea)}>资料与观测</Btn>
  <Btn onClick={()=>revealArea(manageArea)}>管理工具</Btn>
  <Btn onClick={onBack}>返回实例配置</Btn>
 </div></div>
 {instance?.id===instanceId&&release?.instance_id===instanceId&&release.id===instance.active_release_id&&['active','partially_active'].includes(instance.status)&&
  <InstanceBusinessHome key={dualIdentityKey+':'+release.id} {...{instance,release,tasks,loading,statuses,busy}}
   tasksReady={questionDirectory.tasks===dualIdentityKey} onOpen={openBusinessHomeTask} readOpenTasks={dualJSON}/>}
 {switchTarget&&switchTarget.source_id===task?.id&&<section role="alert"><p>当前任务仍有本机说明或待核提交。切换前将按本账号、原任务和原步骤独立归档，取消请求和原提交编号继续保留；此操作不会保存到服务器。</p><Btn disabled={busy} onClick={()=>act(()=>choose(switchTarget.target_id,true))}>保留本机草稿并切换</Btn></section>}
 {error&&<p className="error" role="alert">{error}<Btn onClick={recoverLocalCreation}>读取本机已保存的任务草稿</Btn><Btn disabled={busy} onClick={()=>act(load)}>重新读取保存记录</Btn></p>}{notice&&<p role="status">{notice}</p>}
 {objectReadIssue&&<p role={objectReadIssue.startsWith('正在')?'status':'alert'}>当前对象与执行条件：{objectReadIssue} 新建和推进流程暂不可用；已保存任务、人稿和取消入口仍保留。</p>}
 {historyReadIssue&&<p role="alert">{historyReadIssue} 可按原任务链接单独读取详情；未用空清单冒充已完成核对。</p>}
 {(loading||!release)&&objectAction&&<section className="local-model-card"><h2>核对已保留的对象登记</h2><p>当前配置暂未读到，仍可按原内容与原编号核对服务器结果。</p><Btn primary disabled={busy} onClick={()=>addObject(false)}>核对原登记</Btn>{objectLookup?.found===false&&!objectLookup.retirement&&<Btn disabled={busy} onClick={stopObjectRequest}>停止原登记，保留输入</Btn>}{objectRecoveryIssue&&<><p role="alert">{objectRecoveryIssue}</p><Btn disabled={busy} onClick={recoverObjectRequest}>读取已保存的原登记</Btn></>}</section>}
 {(loading||!release)&&creationAction&&<section className="local-model-card"><h2>核对已保留的发起请求</h2><p>任务名称：{creationAction.title}。当前配置暂未读到，仍可按原编号核对保存结果；原输入保留。</p><Btn primary disabled={busy} onClick={()=>addTask(false)}>核对原发起请求</Btn>{creationStatus?.notFound&&<><Btn disabled={busy} onClick={stopOriginalCreation}>停止原请求，保留输入并重新填写</Btn><p>服务器确认原任务尚未建立后，会永久停止原编号；迟到的旧请求不能再建立任务。</p></>}</section>}
 {(loading||!release)&&!!tasks.length&&<section className="local-model-card"><h2>已保存的业务任务</h2>{tasks.map(item=><article className="media-form" key={item.id}><h3>{item.title}</h3><p>{item.business_name} · {statuses[item.status]||'原任务状态待核对'}</p><Btn disabled={busy} onClick={()=>act(()=>choose(item.id))}>打开原任务</Btn></article>)}</section>}
 {task&&taskMinimized&&(dirty||pendingAction)&&<button className="handling-nav" type="button" onClick={()=>resumeTask(task.id)}>继续填写 · {task.title}</button>}
 <div className="task-contents" hidden={taskMinimized}>
 {task&&isManagedApprovalTask(task)&&<div tabIndex={-1} ref={approvalFocus?taskPanel:null}><TaskApprovalPanelV175 key={account.user_id+':'+account.workspace_id+':approval:'+task.id} task={task} api={json} account={taskAccount} onSaved={graphTaskSaved} onRegisterGuard={registerApprovalTaskGuard}/></div>}
 {task?.graph_runtime&&<GraphHumanBudgetPanel task={task} account={taskAccount} request={json} Btn={Btn}
  onSaved={()=>refreshCurrentTask(task.id)} onRegisterGuard={registerGraphHumanBudgetGuard}/>}
 {task&&task.perception_event&&(task.graph_runtime||isManagedApprovalTask(task))&&<section className="local-model-card"><PerceptionTaskEvidence {...{task,account,Btn}}/></section>}
 {task?.video_workflow_inbox&&<section tabIndex={-1} ref={approvalFocus?null:taskPanel} className="local-model-card"><h2>{task.title}</h2><PerceptionTaskEvidence {...{task,account,Btn}}/><p>这是已保存的视频候选线索。核对画面后可发起该业务的协同流程；所需输入及逐级审批仍需正常办理。</p>{Object.values(task.workflow_runtime?.drafts||{}).filter(item=>typeof item?.note==='string'&&item.note).map((item,index)=><p key={index}>此前保存的处理说明：{item.note}</p>)}{!['workflow_pending','workflow_waiting'].includes(task.status)&&<p>原线索已结束，原画面和处理记录仍可查看。</p>}<Btn primary disabled={busy||!canRun||account.role==='viewer'||!['workflow_pending','workflow_waiting'].includes(task.status)} onClick={prepareVideoTask}>核对线索并发起业务</Btn>{videoLinkedTask&&<Btn disabled={busy} onClick={()=>act(()=>choose(videoLinkedTask))}>打开已保存的办理任务</Btn>}</section>}
 {task?.graph_runtime&&<div tabIndex={-1} ref={approvalFocus||task.video_workflow_inbox?null:taskPanel}><GraphTaskPanel key={account.user_id+':'+account.workspace_id+':'+task.id} task={task} api={json} actor={taskAccount} workspace={account.workspace_id} executionBlockedReason={objectReadIssue||(!approvalExecutionAllowed(task)?'本任务须按已保存的审批状态办理；尚未明确开始或已经转入验收，不能推进原执行。':'')} onSaved={graphTaskSaved} onRegisterGuard={registerGraphPanelGuard}/></div>}
 {task?.graph_runtime&&task.media_daily_task_v226&&<DailyFrameAssessmentPanel key={account.user_id+':'+account.workspace_id+':'+task.id} task={task} account={account} api={json} currentAvailable={frameAssessmentAvailable} onRegisterGuard={registerFrameAssessmentGuard}/>}
 {task&&!task.graph_runtime&&!task.video_workflow_inbox&&(!isManagedApprovalTask(task)||approvalExecutionAllowed(task))&&<section ref={taskPanel} tabIndex={-1} className="local-model-card handling-detail" aria-label="办理当前任务">
 <div className="handling-detail-head"><div><h2>{task.title}</h2><p>{task.business_name} · 固定第 {task.instance_release_number} 版 · {cancelled?'已取消':complete?'流程已完成':(statuses[task.status]||'等待处理')+' · '+(currentStep?.role||currentStep?.agent||'')}</p></div>
 <button type="button" className="handling-nav" onClick={returnToInbox}>↑ 返回任务清单</button></div>
 <FlowPath steps={task.business.flow.steps} current={currentStep} receipts={task.workflow_runtime.receipts}/>
 <div className="handling-columns"><aside className="handling-card handling-evidence">
 <h3>任务依据</h3>
 {ruleHints.length>0&&<div className="handling-hints"><strong>规则提示 · 待核实</strong>
 {ruleHints.map(label=><p key={label}>{label}</p>)}</div>}
 {task.business_advice&&<aside className="info"><strong>由业务中枢建议并确认的新流程</strong><p>{task.business_advice.purpose}</p><p>此任务保留独立的本地处理与人工审核；原线索判断和原分析任务不覆盖。</p></aside>}{task.perception_event&&<PerceptionTaskEvidence {...{task,account,Btn}}/>}{task.perception_signal&&<SignalTaskEvidence {...{task,Btn}}/>}{latestAbilityResult&&<details className="handling-raw"><summary>查看分析过程与结果</summary><AbilityResult receipt={latestAbilityResult} taskId={task.id} account={taskAccount} schema={task.business.flow.steps.find(s=>s.id===latestAbilityResult.step_id)?.execution?.output_schema}/></details>}<WorkflowTaskAudio task={task} receipt={audioReceipt} Btn={Btn}/><WorkflowTaskImages task={task} receipt={latestAbilityResult} Btn={Btn}/><WorkflowTaskScenes task={task} receipt={spatialReceipt} account={account} Btn={Btn}/><WorkflowTaskComparison task={task} receipt={comparisonReceipt} account={account} Btn={Btn}/><h4>接报资料 · 发起时记录</h4>{!task.object_snapshots.length&&<p>未关联业务对象</p>}{(task.business.flow.citations||[]).filter(cite=>cite&&Object.prototype.hasOwnProperty.call(cite,'span_binding_id')).map((cite,i)=><RegionBindingEvidence key={'business:'+i} account={account} marker={task.business.flow.reportSource} citation={cite} Btn={Btn}/>)}{task.object_snapshots.map(obj=><div className="media-form" key={obj.id}><strong>{obj.type_name}</strong>{obj.fields.map(f=><p key={f.key}>{f.label}：{text(obj.attributes[f.key])}{numericObjectField(f.kind)&&fieldUnit(f)&&<small> {fieldUnit(f)}</small>}</p>)}</div>)}{currentStep?.citation&&<div className="media-form"><strong>该步骤的配置依据</strong><p>{currentStep.citation}</p>{currentStep.sourceId&&<Btn disabled={busy} onClick={()=>downloadOriginal(currentStep.sourceId)}>下载所引用的原资料</Btn>}</div>}{(currentStep?.citations||[]).filter(cite=>cite&&Object.prototype.hasOwnProperty.call(cite,'span_binding_id')).map((cite,i)=><RegionBindingEvidence key={'current:'+currentStep.id+':'+i} account={account} marker={task.business.flow.reportSource} citation={cite} Btn={Btn}/>)}</aside><div className="handling-card handling-actions">
 {normalTerminal&&<p role="status" data-workflow-terminal-status={task.status}>流程已结束，当前没有待填写的步骤；已保存结果与历史仍可查看。<Btn disabled={busy} onClick={()=>act(()=>refreshCurrentTask(task.id))}>读取当前任务状态</Btn></p>}
 {!normalTerminal&&(taskAccessBlocked||task.permissions?.reason)&&<p role="alert">当前任务操作权限：{permissionIssue?.reason||task.permissions.reason}。{canSaveNote&&task.native_execution_blocked?'下方保留已保存资料及本机人稿。保存处理说明不会推进流程。':'下方保留上次已保存资料及本机人稿；请核对当前权限后再提交。'}<Btn disabled={busy} onClick={()=>act(()=>refreshCurrentTask(task.id))}>核对当前任务权限与状态</Btn></p>}
 {task.dual_handoff&&<SignalResponseAcknowledgement key={dualIdentityKey+':'+task.id} {...{task,instanceId,account,Btn}} onViewTask={(id,checkEntry)=>act(()=>choose(id,false,checkEntry))} onChanged={()=>refreshCurrentTask(task.id)} onVerified={setDualProof} onRegisterGuard={fn=>{ackGuard.current=fn;}}/>}
  {task.manual_draft_conflict&&<section role="alert"><h3>服务器已保存另一份步骤说明</h3><p>本页输入和原提交仍保留，尚未覆盖服务器新稿。请先对照，再明确继续保存当前内容。</p><p>服务器说明：{task.manual_draft_conflict.draft.note||"未填写"}</p><p>服务器分支：{task.manual_draft_conflict.draft.branch==null?"未选择":task.manual_draft_conflict.draft.branch?"条件满足":"条件不满足"} · 代处理原因：{task.manual_draft_conflict.draft.override_reason||"未填写"} · 判断：{({abnormal:'业务异常',not_abnormal:'不是业务异常',uncertain:'尚不能判断'})[task.manual_draft_conflict.draft.perception_decision]||"未填写"}</p><Btn disabled={busy} onClick={()=>{preserveHumanDraft();const next={...live.current.task,manual_draft_conflict:null};live.current={...live.current,task:next};setTask(next);setNotice("本页原稿已独立保留；已核对服务器新稿，后续保存仍需单独提交。");}}>已核对服务器新稿，保留本页说明</Btn></section>}
 <WorkflowAbilityRecovery task={task} account={taskAccount} Btn={Btn} accessBlocked={taskAccessBlocked} onPermissionIssue={markPermissionIssue}/>
 <LinkedSignalReviews {...{task,account,Btn}}/>
 {task.evidence_assessment&&<section className="media-form"><h3>数据管理送来的资料缺口</h3><p>用途：{task.evidence_assessment.request.purpose}。这是发起时保存的核查，不是当前状态结论；原件、时间和范围仍需核实。</p>{task.evidence_assessment.question_reference&&<><strong>原自然语言问题</strong><p>{task.evidence_assessment.question_reference.original_question}</p><p>模型只提出条件，执行范围由用户确认；未支持要求保留，尚未成为完整业务回答。</p></>}{task.evidence_assessment.result.objects.map(o=><div key={o.object.id}><strong>{o.object.name}</strong><ul>{o.gaps.map((g,i)=><li key={i}>{g.message}</li>)}</ul></div>)}<h4>原处理依据</h4>{task.evidence_assessment.result.records.map(r=><p key={r.key}>{r.name} · {r.integrity_verified?'发起核查时来源已核对':'发起核查时来源需要恢复'}。{r.task_id&&<Btn disabled={busy} onClick={()=>act(()=>choose(r.task_id))}>查看原处理任务与证据</Btn>}</p>)}<p>这些引用保留核查时的版本；新增资料或原件变化后应重新核查，不能通过结束本流程自动消除资料缺口。</p></section>}
 {cancelled?<><h3>任务已取消</h3><p>{task.cancellation.reason}</p>{task.cancellation.retained_note&&<p>保留的处理说明：{task.cancellation.retained_note}</p>}</>:complete?<><h3>已保存结果</h3><p>{dualSlot==='response'?'人工响应流程结果已保存；不代表异常已核实或现场处置已经完成。':dualSlot==='verification'?'本路核验流程与判断已保存，人工响应任务独立推进；不自动更新对象正式状态或发布经验。':'本业务的确认流程已到达结束节点，数据管理智能体已保存候选经验回执。未经评估的经验不会直接发布。'}</p>{task.perception_review&&<p>已保存业务判断：{({abnormal:'业务异常',not_abnormal:'不是业务异常',uncertain:'尚不能判断'})[task.perception_review.decision]}。</p>}</>:pendingReview?<><h3>等待负责人核查</h3><p>线索已送达“{task.business_name}”，按发起时确认的第 {task.instance_release_number} 版流程处理。开始核查不会自动确认异常。</p><p>负责人：{task.roles[currentStep?.role]?.username||currentStep?.role}</p>{taskRole==='admin'&&task.roles[currentStep?.role]?.user_id!==account.user_id&&<Field label="管理员代处理原因（本人负责时无需填写）"><input aria-label="管理员代处理原因" disabled={busy||!!pendingAction} value={override} onChange={e=>setOverride(e.target.value)}/></Field>}<div className="actions"><Btn primary disabled={busy||taskAccessBlocked||!canRun||taskRole==='viewer'} onClick={()=>act(async()=>{const value=await json('/workspace/tasks/'+task.id+'/start-review',{method:'POST',body:JSON.stringify({version:task.version,override_reason:override})});setTask({...task,...value});await load();setNotice('已按确认流程开始核查，原视频和对象快照保留。');})}>开始业务核查</Btn><Btn disabled={busy||taskRole==='viewer'} onClick={()=>setCancelOpen(!cancelOpen)}>取消任务</Btn></div></>:currentStep?.agent!=='人工确认'?<WorkflowAutomaticStep executionBlockedReason={objectReadIssue||''} task={task} step={currentStep} account={taskAccount} accessBlocked={taskAccessBlocked} onPermissionIssue={markPermissionIssue} Btn={Btn} onRefresh={()=>refreshCurrentTask(task.id)} onCancel={()=>setCancelOpen(!cancelOpen)}/>:<><StepBrief step={currentStep} actor={account.user_id&&task.roles[currentStep?.role]?.user_id===account.user_id?'我':task.roles[currentStep?.role]?.username}/>{currentStep?.condition&&<Field label={'核对条件：'+currentStep.condition}><select aria-label="业务流程分支选择" disabled={busy||!!pendingAction||!canSaveNote} value={branch} onChange={e=>{setBranch(e.target.value);localNote(note,e.target.value,override);}}><option value="">请根据依据选择</option><option value="yes">满足 → {destinationLabel(task.business.flow.steps,currentStep)}</option><option value="no">不满足 → {destinationLabel(task.business.flow.steps,currentStep,true)}</option></select></Field>}{(task.perception_event||task.perception_signal||dualSlot==='verification')&&dualSlot!=='response'&&<Field label="业务异常判断（结束流程前必须填写）"><select aria-label="业务异常判断" disabled={busy||!!pendingAction||!canSaveNote} value={verdict} onChange={e=>{setVerdict(e.target.value);localNote(note,branch,override,e.target.value);}}><option value="">请核对原依据并判断</option><option value="abnormal">确认为业务异常</option><option value="not_abnormal">不是业务异常</option><option value="uncertain">证据不足，尚不能判断</option></select></Field>}{dualSlot==='response'&&!task.dual_handoff_view?.slots.response.ack&&<p role="status">请先在上方明确接收此人工响应待办，才可完成步骤；当前处理说明可以先保存，不需等待核验。</p>}<Field label="处理结果或核对说明"><textarea aria-label="业务步骤处理结果" disabled={busy||!!pendingAction||!canSaveNote} rows={4} value={note} onChange={e=>localNote(e.target.value)}/></Field>{notice&&<p className="handling-notice" role="status">{notice}</p>}{error&&<p className="error" role="alert">{error}</p>}<p>{dirty?'尚未保存到服务器':'处理说明保存后可继续填写。'}</p>{taskRole==='admin'&&task.roles[currentStep?.role]?.user_id!==account.user_id&&<Field label="代其他负责人处理的原因（本人负责时无需填写）"><input aria-label="管理员代处理原因" disabled={busy||!!pendingAction||!canSaveNote} value={override} onChange={e=>{setOverride(e.target.value);localNote(note,branch,e.target.value);}}/></Field>}<div className="actions"><Btn disabled={busy||!!pendingAction||!dirty||!canSaveNote} onClick={()=>act(saveNote)}>保存处理说明</Btn><Btn primary disabled={busy||!canComplete||!!task.native_execution_blocked||!!task.native_execution_waiting||!!task.native_goal_timed_out||!!task.native_goal_cancelled||!note.trim()||!!pendingAction||currentStep?.condition&&branch===''} onClick={()=>finish()}>保存结果并继续流程</Btn>{task.native_execution_waiting&&<p role="status">先采用、拒绝或停止当前已批准的只读执行，再继续原人工流程；处理说明仍可保存。</p>}{pendingAction&&<Btn primary disabled={busy||taskRole==='viewer'||taskAccessBlocked} onClick={()=>finish(true)}>核对并重试已提交结果</Btn>}<Btn disabled={busy||taskAccessBlocked||task.permissions?.can_cancel===false||taskRole==='viewer'} onClick={()=>setCancelOpen(!cancelOpen)}>取消任务</Btn></div></>}
 <WorkflowCancellation key={'cancel:'+task.id} task={{...task,permission_issue:taskAccessBlocked}} account={taskAccount} Btn={Btn} open={cancelOpen} onClose={()=>setCancelOpen(false)} onBeforeSend={preserveHumanDraft} retainedNote={note} onBusy={setBusy} onPermissionIssue={markPermissionIssue} onSaved={()=>refreshCurrentTask(task.id)}/>
 {recovered&&<div className="error"><p>之前步骤的未送达内容已在本机独立保留，当前流程可能已有变化；不会自动写入新步骤。</p>{(recovered.drafts||[{draft:recovered}]).map((entry,index)=><article key={index}><h4>保留说明 {index+1}</h4><p style={{whiteSpace:'pre-wrap'}}>{entry.draft.note}</p>{entry.draft.branch&&<p>原分支：{entry.draft.branch==='yes'?'条件满足':'条件不满足'}。</p>}{entry.draft.override&&<p>原代处理原因：{entry.draft.override}</p>}{entry.draft.verdict&&<p>原核查判断：{({abnormal:'业务异常',not_abnormal:'不是业务异常',uncertain:'尚不能判断'})[entry.draft.verdict]||'原判断已保留'}。</p>}{entry.draft.step_id===task.workflow_runtime.current_step_id&&<Btn disabled={busy} onClick={()=>act(()=>restoreArchivedNote(entry.draft))}>恢复本机说明到当前步骤（仍未保存）</Btn>}{entry.draft.action&&<Btn disabled={busy||taskRole==='viewer'} onClick={()=>recoverPreviousCompletion(entry.draft)}>核对原步骤已提交结果</Btn>}</article>)}</div>}</div></div>
 <details className="handling-folder" key={'goal:'+task.id} open={!!(task.native_execution_blocked||task.native_execution_waiting||task.native_goal_timed_out||task.native_goal_cancelled)}>
 <summary>业务目标与资料查询（可选）</summary><NativeGoalStudio executionBlockedReason={objectReadIssue||''} onOpenTask={identity=>act(()=>choose(identity))} taskOptions={tasks} key={task.id} {...{task,Btn}} account={taskAccount} accessBlocked={taskAccessBlocked} onPermissionIssue={markPermissionIssue} stopLocked={busy||taskAccessBlocked} onBeforeStop={preserveHumanDraft} onRegisterGuard={fn=>{queryGuard.current=fn;}} locked={dirty||!!pendingAction||busy} onChanged={()=>refreshCurrentTask(task.id)} onTemporalState={(identity,value)=>setTask(previous=>previous?.id===identity?{...previous,native_goal_timed_out:value}:previous)}/></details>
 <details key={'receipts:'+task.id} className="handling-folder"><summary>已处理步骤与回执（{task.workflow_runtime.receipts.length}）</summary>{!task.workflow_runtime.receipts.length?<p>尚无完成步骤。</p>:task.workflow_runtime.receipts.map(r=><div className="media-form" key={r.request_id}><strong>{r.step_name} · {r.output_name}</strong><p>{r.note}</p>{'output' in r&&<details><summary>查看此步骤保存的能力结果</summary><AbilityResult receipt={r} taskId={task.id} account={taskAccount} schema={task.business.flow.steps.find(s=>s.id===r.step_id)?.execution?.output_schema}/></details>}{task.business.flow.steps.find(s=>s.id===r.step_id)?.sourceId&&<details><summary>查看此步骤的原文依据</summary><p>{task.business.flow.steps.find(s=>s.id===r.step_id).citation}</p><Btn disabled={busy} onClick={()=>downloadOriginal(task.business.flow.steps.find(s=>s.id===r.step_id).sourceId)}>下载此步骤引用原件</Btn></details>}{(task.business.flow.steps.find(s=>s.id===r.step_id)?.citations||[]).filter(cite=>cite&&Object.prototype.hasOwnProperty.call(cite,'span_binding_id')).map((cite,i)=><RegionBindingEvidence key={'history:'+r.request_id+':'+i} account={account} marker={task.business.flow.reportSource} citation={cite} Btn={Btn}/>)}<small>{r.role} · {new Date(r.at).toLocaleString('zh-CN',{timeZone:'Asia/Shanghai'})}{r.override_reason?' · 代处理原因：'+r.override_reason:''}</small></div>)}
 </details></section>}
 {task&&<details className="local-model-card handling-folder" key={'analysis:'+task.id}>
 <summary>补充资料与智能分析</summary>
 {task&&<WorkflowTaskSound key={account.user_id+':'+account.workspace_id+':sound:'+task.id} account={taskAccount} taskId={task.id} taskVersion={task.version} Btn={Btn} onReload={()=>refreshCurrentTask(task.id)} onRegisterGuard={registerSoundResultGuard}/>}
 {task&&<TaskPixelResultsV250 key={account.user_id+':'+account.workspace_id+':pixel:'+task.id} account={taskAccount} instanceId={instanceId} taskId={task.id} Btn={Btn} onChanged={()=>refreshCurrentTask(task.id)} onRegisterGuard={registerPixelResultsGuard}/>}
 {task&&<SameGoalAdviceV310 key={account.user_id+':'+account.workspace_id+':business-advice:'+task.id} account={taskAccount} task={task} Btn={Btn} requestJSON={json} onRegisterGuard={registerSameGoalAdviceGuard} onSaved={()=>refreshCurrentTask(task.id)}/> }
 {task?.workflow_runtime&&['admin','operator','viewer'].includes(account.role)&&<NativeSensorEvidence key={account.user_id+':'+account.workspace_id+':'+account.role+':sensor:'+task.id} account={account} task={task} Btn={Btn}/>}
 {task?.workflow_runtime&&['admin','operator','viewer'].includes(account.role)&&<NativeSensorAnalysis key={account.user_id+':'+account.workspace_id+':'+account.role+':sensor-analysis:'+task.id} account={account} task={task} Btn={Btn}/>}
 </details>}
 </div>
 {loading?<p>正在读取当前配置；已保存任务会独立显示。</p>:!release?<p>当前启用版本尚未读到，新任务暂不可发起；已保存任务仍可查看。</p>:<>

 <details className="local-model-card" ref={objectArea}><summary>查看业务对象</summary><div className="section-title"><h2>业务对象</h2><Btn primary disabled={!canRun||busy||account.role==='viewer'} onClick={()=>setShowObject(!showObject)}>登记对象</Btn></div>{!objects.length?<p>先登记该业务需要处理的对象，字段来自初始化时确认的定义。</p>:objects.map(o=>{const state=taskObjectState(o,release.id);return <p key={o.id}><strong>{state.label}</strong> · {state.type} · {state.description}{!state.usable&&<><br/><small>{state.reason}</small></>}</p>;})}
 {showObject&&<div className="media-form">{objectAction&&<p className="info">上次对象请求待核对；重试使用原字段，避免重复登记。</p>}<fieldset style={{border:0,padding:0}} disabled={busy||!!objectAction}><Field label="对象类型"><select aria-label="登记对象类型" value={type} onChange={e=>{setType(e.target.value);setAttributes({});}}>{catalog.map(t=><option value={t.key} key={t.key}>{t.name}</option>)}</select></Field>{objectType?.fields.map(f=><Field key={f.key} label={f.label+(f.required?'（必填）':'')}><input aria-label={'对象字段 '+f.label} type={f.kind==='日期'?'date':f.kind==='是否'?'checkbox':'text'} inputMode={['数值','整数'].includes(f.kind)?'decimal':undefined} checked={f.kind==='是否'?!!attributes[f.key]:undefined} value={f.kind==='是否'?undefined:numericObjectField(f.kind)&&typeof attributes[f.key]==='number'?numericDisplay(attributes[f.key]):attributes[f.key]??''} onChange={e=>{const next={...attributes};if(f.kind==='是否')next[f.key]=e.target.checked;else if(e.target.value==='')delete next[f.key];else next[f.key]=e.target.value;setAttributes(next);}}/>{numericObjectField(f.kind)&&<small>{fieldUnit(f)?'单位：'+fieldUnit(f)+'；按此单位录入，系统不自动换算。':'单位未明确；保持原始数值，不推断或换算单位。'}</small>}</Field>)}<Field label="业务编号（可选）"><input aria-label="对象业务编号" value={reference} onChange={e=>setReference(e.target.value)}/></Field></fieldset><p>未提交字段暂存在本机浏览器；保存对象后进入服务器业务记录。</p>{objectRecoveryIssue&&<p role="alert">{objectRecoveryIssue} 原内容仍保留。</p>}<div className="actions"><Btn primary disabled={busy||(!objectAction&&!!objectReadIssue)} onClick={()=>addObject(false)}>{objectAction?'核对原登记':'保存对象'}</Btn>{objectRecoveryIssue&&<Btn disabled={busy} onClick={recoverObjectRequest}>读取已保存的原登记</Btn>}{objectAction&&objectLookup?.found===false&&!objectLookup.retirement&&<><Btn disabled={busy||!!objectReadIssue} onClick={()=>addObject(true)}>按原内容重试登记</Btn><Btn disabled={busy} onClick={stopObjectRequest}>停止原登记，保留输入</Btn></>}<Btn disabled={busy||!!objectAction} onClick={()=>setShowObject(false)}>取消登记</Btn></div></div>}</details>
 <RelationWorkspace key={account.workspace_id+':'+account.username+':'+instanceId+':'+release.id} {...{instanceId,release,account,Btn}} locked={dirty||!!pendingAction||busy} onRegisterGuard={fn=>{relationGuard.current=fn;}}/>
 <SignalDualInbox key={dualIdentityKey} {...{instanceId,account,Btn}} selectedTaskId={taskMinimized?null:task?.id} onViewTask={(id,checkEntry)=>act(()=>choose(id,false,checkEntry))}/>
  <details ref={tasksOverviewTarget} className="local-model-card" open={legacyTasksOpen} onToggle={e=>setLegacyTasksOpen(e.currentTarget.open)}><summary>查看与发起业务任务</summary><div className="section-title"><h2>业务任务</h2><Btn primary disabled={!canRun||!objects.some(x=>taskObjectState(x,release.id).usable)&&!selectedObjects.length||busy||account.role==='viewer'} onClick={toggleTaskForm}>发起业务任务</Btn></div>
 {showTask&&<div className="media-form">{videoHandoff&&<section className="info"><strong>本次任务关联已保存的视频线索</strong><p>已固定原业务、对象、视频和画面。请填写本业务的必需输入；线索仍需人工核查。</p><Btn disabled={busy||!!creationAction} onClick={()=>{try{saveTaskForm(localStorage,formKey,{...creationForm(),videoHandoff:null});setVideoHandoff(null);}catch(e){setError(e.message);}}}>解除视频线索关联</Btn></section>}<Btn onClick={showTaskFormHistory}>查看本机保留的任务草稿</Btn>{taskFormHistory&&<section className="media-form"><h3>本机任务草稿</h3><p>各窗口独立保存；发起请求另有原编号保护。</p>{taskFormHistory.slice(0,inputHistoryLimit).map((row,index)=><article className="media-form" key={row.key}><h4>{row.form.title||'未命名任务'} · 草稿 {index+1}</h4><p>{new Date(row.at).toLocaleString('zh-CN',{timeZone:'Asia/Shanghai'})} · 已选 {row.form.selectedObjects?.length||0} 个对象{row.form.creationAction?' · 原请求待核对':''}</p><Btn disabled={busy||!!creationAction||!!row.form.creationAction||row.scope.release_id!==release.id} onClick={()=>restoreTaskFormHistory(row)}>恢复这份任务草稿</Btn></article>)}{!taskFormHistory.length&&<p>尚无保留记录。</p>}{taskFormHistory.length>inputHistoryLimit&&<Btn onClick={()=>setInputHistoryLimit(limit=>limit+30)}>显示更多任务草稿</Btn>}<Btn onClick={()=>setTaskFormHistory(null)}>收起任务草稿</Btn></section>}{needsGraphInputs&&<><Btn disabled={busy} onClick={showInputHistory}>查看保留的业务输入</Btn>{inputHistory&&<section className="media-form"><h3>保留的业务输入</h3>{!inputHistory.length?<p>尚无保留记录。</p>:inputHistory.slice(0,inputHistoryLimit).map((row,index)=>{let usable=false;try{checkedTaskInputDraft(row.draft,graphInputMetadata,graphInputScope);usable=true;}catch{}return <article className="media-form" key={row.key}><h4>{row.title||'未命名任务'} · 保留稿 {index+1}</h4><p>{new Date(row.at).toLocaleString('zh-CN',{timeZone:'Asia/Shanghai'})} · 已选 {row.selectedObjects.length} 个对象</p>{usable?Object.entries(row.draft.values).filter(([,v])=>v.mode!=='unset').map(([field,v])=><p key={field}>{graphInputMetadata.user_input_schema.properties[field]?.title||'业务输入'}：{graphInputMetadata.entity_fields.some(e=>e.field===field)?(objects.find(o=>o.id===v.raw)?.reference||'原关联对象（请核对对象选择）'):(taskInputHistoryLabel(graphInputMetadata,field,v)??(v.mode==='null'?'明确为空':v.raw))}</p>):<p>属于其他业务或发布版本；原输入保留，不能直接写入本次任务。</p>}<Btn disabled={busy||!!creationAction||!usable} onClick={()=>restoreInputHistory(row)}>恢复这份业务输入与对象选择</Btn></article>;})}<>{inputHistory.length>inputHistoryLimit&&<Btn onClick={()=>setInputHistoryLimit(limit=>limit+30)}>显示更多保留输入</Btn>}<Btn onClick={()=>setInputHistory(null)}>收起保留输入</Btn></></section>}</>}{creationAction&&<p className="info">上次任务请求待核对；重试使用原内容避免重复发起。确认未保存前，请保留原输入。</p>}
 <fieldset disabled={!!creationAction} style={{border:0,padding:0}}><Field label="选择业务"><select aria-label="发起任务业务" value={business} onChange={e=>chooseTaskBusiness(e.target.value)}>{release.snapshot.businesses.filter(b=>instance.enabled_business_ids.includes(b.id)).map(b=><option value={b.id} key={b.id}>{b.name}</option>)}</select></Field><Field label="任务名称"><input aria-label="业务任务名称" value={title} onChange={e=>setTitle(e.target.value)}/></Field><p>选择需要处理的对象：</p><TaskObjectChoices objects={objects} selected={selectedObjects} releaseID={release.id} onChange={setSelectedObjects} disabled={!!creationAction}/>
 {pixelCandidate&&<TaskPixelPairPickerV250 key={pixelInputScopeKey} account={account} context={pixelContext} value={pixelPairDraft} onChange={changePixelPair} onOptions={value=>setPixelInputInfo({scopeKey:pixelInputScopeKey,value})} onState={value=>setPixelInputStatus({scopeKey:pixelInputScopeKey,value})} onRegisterGuard={registerPixelInputGuard} enabled={canRun} disabled={!!creationAction} Btn={Btn}/>}{pixelPairIssue&&!creationAction&&<p role="status">{pixelPairIssue}</p>}
 {needsGraphInputs&&<GraphTaskInputs metadata={graphInputMetadata} scope={graphInputScope} draft={graphInputDraft} objects={objects} selectedObjects={selectedObjects} requestJSON={dualJSON} requestRole={account.role} onPolicyOptions={(key,record)=>{monitorPolicyOptions.current[key]=record;}} disabled={!!creationAction} error={graphInputReadError} onChange={changeGraphInputs} onReset={()=>{try{resetGraphInputs();}catch(e){setError(e.message);}}}/>}{selectionIssues.length>0&&!creationAction&&<p className="error" role="alert">已有 {selectionIssues.length} 项选择暂不可用于当前任务。原输入和选择保留，请核对下方原因后刷新，或取消失效选择。</p>}<TaskGoalFields form={goalForm} onChange={setGoalForm} metadata={goalMetadata} title={title}/>{goalForm.enabled&&<><NativeRelationEditor form={goalForm} onChange={setGoalForm} metadata={goalMetadata} disabled={!!creationAction}/><NativeQueryEditor form={goalForm} onChange={setGoalForm} metadata={goalMetadata} disabled={!!creationAction}/><ToolGoalCriteria form={goalForm} onChange={setGoalForm} metadata={goalMetadata} disabled={!!creationAction}/></>}<Btn disabled={busy||!!creationAction} onClick={()=>setGoalToolRefresh(value=>value+1)}>刷新本业务工具清单</Btn></fieldset>
 {soundRequired&&<SoundInputPanel instanceId={instanceId} account={account} selected={selectedSounds} onChange={setSelectedSounds} disabled={!!creationAction} onRegisterGuard={registerSoundInputGuard} Btn={Btn} Field={Field}/>}
 {audioRequired&&<TaskAudioPicker instanceId={instanceId} account={account} selected={selectedAudio} onChange={setSelectedAudio} disabled={!!creationAction} onBusy={setAudioBusy} Btn={Btn} Field={Field}/>} {imageRequired?<TaskImagePicker instanceId={instanceId} selected={selectedImages} onChange={setSelectedImages} required={imageRequired} disabled={!!creationAction} onBusy={setImageBusy} Btn={Btn}/>:(!pixelInputMetadata?.pixel_pair_required||pixelInputMetadata?.legacy_images_allowed||selectedImages.length>0)&&<details open={selectedImages.length>0||undefined}><summary>附加任务图片（可选）</summary><TaskImagePicker instanceId={instanceId} selected={selectedImages} onChange={setSelectedImages} required={imageRequired} disabled={!!creationAction} onBusy={setImageBusy} Btn={Btn}/></details>}{comparisonRequired&&<TaskScenePicker instanceId={instanceId} account={account} selected={comparisonScenes} onChange={setComparisonScenes} comparison confirmed={comparisonConfirmed} onConfirm={setComparisonConfirmed} disabled={!!creationAction} onBusy={setComparisonBusy} Btn={Btn} Field={Field}/>} {sceneRequired?<TaskScenePicker instanceId={instanceId} account={account} selected={selectedScenes} onChange={setSelectedScenes} required={sceneRequired} disabled={!!creationAction} onBusy={setSceneBusy} Btn={Btn} Field={Field}/>:<details open={selectedScenes.length>0||undefined}><summary>附加空间影像（可选）</summary><TaskScenePicker instanceId={instanceId} account={account} selected={selectedScenes} onChange={setSelectedScenes} required={sceneRequired} disabled={!!creationAction} onBusy={setSceneBusy} Btn={Btn} Field={Field}/></details>}
 <p>未提交表单暂存在本机浏览器；保存成功后才进入服务器业务记录。</p><div className="actions"><Btn primary disabled={busy||!creationAction&&(!!objectReadIssue||pixelCandidate&&(!pixelInputReady||!!pixelPairIssue||!graphDraftSafe)||needsGraphInputs&&(!graphInputMetadata||!!graphInputReadError||!graphDraftSafe)||imageBusy||sceneBusy||comparisonBusy||audioBusy||audioRequired&&selectedAudio.length!==1||soundRequired&&selectedSounds.length!==1||!creationAction&&(selectionIssues.length>0||goalForm.enabled&&!goalForm.fields?.length)||!title.trim()||!selectedObjects.length||imageRequired&&selectedImages.length!==1||sceneRequired&&selectedScenes.length!==1||comparisonRequired&&(comparisonScenes.length!==2||comparisonScenes.some(id=>!id)||comparisonScenes[0]===comparisonScenes[1]||!comparisonConfirmed))} onClick={()=>addTask(false)}>{creationAction?'核对原发起请求':'保存并打开任务'}</Btn>{creationAction&&creationStatus?.notFound&&<Btn disabled={busy} onClick={()=>addTask(true)}>按原内容重试发起</Btn>}{creationAction&&creationStatus?.notFound&&<><Btn disabled={busy} onClick={stopOriginalCreation}>停止原请求，保留输入并重新填写</Btn><p>服务器确认原任务尚未建立后，会永久停止这个原请求；随后可以修改输入。若原任务已保存，请直接打开原任务。</p></>}{creationAction&&<p role="status">原发起请求仍保留；只核对原编号不会重新运行流程。{creationStatus?.rejected?'服务器已拒绝这份原请求，请核对原因；原记录未删除。':''}</p>}<Btn disabled={!!creationAction} onClick={toggleTaskForm}>取消发起</Btn></div></div>}
 {!tasks.length?<p>还没有任务。这里处理具体业务，初始化页面负责确定业务配置。</p>:tasks.map(t=><article className="media-session" key={t.id}><h3>{t.title}</h3><p>{t.business_name} · 第 {t.instance_release_number} 版 · {statuses[t.status]||'待核对'}</p>{t.perception_event&&<p>视频内 {t.perception_event.from_seconds.toFixed(1)}—{t.perception_event.to_seconds.toFixed(1)} 秒 · 本片段轨迹 {t.perception_event.track_ref}</p>}<Btn disabled={busy} onClick={()=>act(()=>choose(t.id))}>打开任务：{t.title}</Btn></article>)}
 </details>





 </>}
 <details ref={resourceArea} className="local-model-card handling-folder"><summary>资料、观测与接入</summary>
 <InstanceCapabilityOverview key={dualIdentityKey+':'+(release?.id||'')} {...{instanceId,instance,release,account,Btn}} onObservation={()=>openRetainedOverviewTarget(observationOverviewTarget)} onDevice={()=>openRetainedOverviewTarget(deviceOverviewTarget)} onDocuments={openOverviewDocuments} onTasks={openOverviewTasks}/>
<div className="actions"><Btn onClick={toggleAudioStreams}>{audioStreamOpen?'收起设备音轨':'设备音轨与声音监测'}</Btn><Btn onClick={toggleMaterialQuery}>{materialQueryOpen?'收起资料与观测问答':'资料与观测问答'}</Btn><Btn onClick={toggleDaily}>{dailyOpen?'收起每日资料自动任务':'每日资料自动任务'}</Btn><Btn onClick={toggleRuntimeDocuments}>{runtimeDocumentsOpen?'收起运行期资料':'管理运行期资料'}</Btn><Btn onClick={toggleBusinessData}>{businessDataOpen?'收起业务数据':'接入业务数据'}</Btn><Btn onClick={toggleApprovalSettings}>{approvalSettingsOpen?'收起组织与审批设置':'组织与审批设置'}</Btn><Btn onClick={()=>setSimulationOpen(value=>!value)}>{simulationOpen?'收起模拟设备验证':'模拟设备验证'}</Btn></div>
 {audioStreamMounted&&release?.id&&<div hidden={!audioStreamOpen}><AudioStreamWorkspacePanel key={[account.user_id,account.workspace_id,instanceId].join(':')} account={account} instanceId={instanceId} releaseID={release?.id} Btn={Btn} Field={Field} onRegisterGuard={registerAudioStreamGuard} focusStreamId={focusAudioStream} onFocusConsumed={id=>setFocusAudioStream(value=>value===id?null:value)}/></div>}
 {materialQueryMounted&&<div hidden={!materialQueryOpen}><InstanceMaterialQueryPanel key={account.user_id+':'+account.workspace_id+':'+instanceId} account={account} instanceId={instanceId} instanceName={instance?.id===instanceId?instance.name:null} tasks={questionDirectory.tasks===dualIdentityKey?tasks.filter(t=>!t.instance_id||t.instance_id===instanceId).map(t=>({id:t.id,label:t.title||t.business_name||'原业务任务'})):[]} objects={questionDirectory.objects===dualIdentityKey?objects.filter(o=>!o.instance_id||o.instance_id===instanceId).map(o=>({id:o.id,label:objectName(o,catalog)})):[]} directoryCurrent={questionDirectory.tasks===dualIdentityKey&&questionDirectory.objects===dualIdentityKey} api={json} visible={materialQueryOpen} currentAvailable={materialQueryAvailable} onRegisterGuard={registerInstanceQueryGuard} onIdentityInvalid={()=>setMaterialIdentityDenied(true)} onOpenTask={(id,check)=>act(()=>choose(id,false,check))} Btn={Btn} Field={Field}/></div>}
 {dailyMounted&&<div hidden={!dailyOpen}><DailyTaskIntentsPanel key={account.user_id+':'+account.workspace_id+':'+instanceId} account={account} instanceId={instanceId} api={json} visible={dailyOpen} currentAvailable={dailyAvailable} onRegisterGuard={registerDailyGuard} onViewTask={(id,check)=>act(()=>choose(id,false,check))}/></div>}
 <span ref={documentsOverviewTarget}/>{runtimeDocumentsOpen&&<RuntimeDocumentStudio key={account.user_id+':'+account.workspace_id+':'+instanceId} account={account} instanceId={instanceId} Btn={Btn} Field={Field} onRegisterGuard={registerRuntimeDocumentsGuard}/>}
 {businessDataOpen&&<BusinessDataStudio key={account.user_id+':'+account.workspace_id+':'+instanceId} account={account} instanceId={instanceId} Btn={Btn} Field={Field} onRegisterGuard={registerBusinessDataGuard} onImported={()=>load({freshAfterCurrent:false})}/>}
 {simulationOpen&&<SimulationIntegrationV176 api={json} scope={{actor_id:account.user_id,workspace_id:account.workspace_id,role:account.role,instance_id:instanceId}} onOpenTask={(identity,entryCheck)=>choose(identity,false,()=>{if(entryCheck&&!entryCheck())throw Error('账号或页面已变化，原任务入口保留，请重新读取。');})}/>}
 {approvalSettingsOpen&&<ApprovalSettingsV175 key={account.user_id+':'+account.workspace_id+':'+instanceId} api={json} account={account} instanceId={instanceId} businesses={release?.snapshot?.businesses||[]} onRegisterGuard={registerApprovalSettingsGuard}/>}
 <RetainedWorkspaceSectionV142 key={'audio:'+dualIdentityKey} scopeKey={dualIdentityKey} summary="本实例的本地语音结果来源与原请求找回" ref={nativeSourcePanel}><NativeGraphSourcesPanelV136 key={dualIdentityKey} account={account} instanceId={instanceId} instanceName={instance?.name} Btn={Btn} onBusy={value=>{nativeSourceProtected.current=value;}}/></RetainedWorkspaceSectionV142>
 <RetainedWorkspaceSectionV142 key={'learned:'+dualIdentityKey} scopeKey={dualIdentityKey} summary="本实例的变化候选来源与原请求找回"><LearnedGraphSourcesPanelV141 key={dualIdentityKey} account={account} instanceId={instanceId} instanceName={instance?.name} Btn={Btn} onBusy={value=>{learnedSourceProtected.current=value;}}/></RetainedWorkspaceSectionV142>
 <RetainedWorkspaceSectionV142 key={'signals:'+dualIdentityKey} scopeKey={dualIdentityKey} summary="异常通知与业务核查"><SignalStudio key={instanceId} onOpenAudioStream={(iid,sid,check)=>act(()=>openAudioStream(iid,sid,check))} {...{instanceId,account,release,Btn}} enabled={canRun} onViewAssessment={id=>setAdviceAssessment({id,stamp:Date.now()})} enabledBusinesses={instance?.enabled_business_ids||[]} objects={perceptionObjects} releaseID={release?.id||null} onRegisterGuard={fn=>{routingGuard.current=fn;}} onViewTask={(id,checkEntry)=>act(()=>choose(id,false,checkEntry))}/></RetainedWorkspaceSectionV142>
 <RetainedWorkspaceSectionV142 key={'pixel-machine:'+dualIdentityKey} scopeKey={dualIdentityKey} summary="机器图像比较成果与登记日汇总"><PixelMachineStudioV250 key={dualIdentityKey} {...{account,instanceId,Btn,tasks}} objects={perceptionObjects} onRegisterGuard={registerPixelMachineGuard} onViewTask={(id,checkEntry)=>act(()=>choose(id,false,checkEntry))}/></RetainedWorkspaceSectionV142>
 <RetainedWorkspaceSectionV142 key={'needs:'+dualIdentityKey} scopeKey={dualIdentityKey} summary="业务资料需求与缺口处理"><DataNeedStudio key={instanceId} {...{instanceId,account,Btn}} onRegisterGuard={registerDataNeedGuard}/></RetainedWorkspaceSectionV142>
 <RetainedWorkspaceSectionV142 key={'objects:'+dualIdentityKey} scopeKey={dualIdentityKey} summary="查看对象状态与依据"><ObjectStateStudio key={instanceId} {...{instanceId,account,Btn,formKey,canWrite:canRun&&account.role!=='viewer'}} onRegisterGuard={registerObjectStateGuard} objects={perceptionObjects} releaseID={release?.id||null} onOpenTask={(id,checkEntry)=>act(()=>choose(id,false,checkEntry))}/></RetainedWorkspaceSectionV142>
 <RetainedWorkspaceSectionV142 key={'monitor-scheduling:'+dualIdentityKey} scopeKey={dualIdentityKey} summary="来源监测与采集方式"><MonitorSchedulingStudioV253 key={dualIdentityKey} {...{account,instanceId,Btn}} onRegisterGuard={registerMonitorSchedulingGuard}/></RetainedWorkspaceSectionV142>
 <RetainedWorkspaceSectionV142 key={'assessment:'+dualIdentityKey} scopeKey={dualIdentityKey} summary="核查对象资料是否足够" forceOpen={!!adviceAssessment||hasSupplementRecoveryLocalKeys(localStorage,account,instanceId)}><EvidenceAssessmentStudio initialAssessment={adviceAssessment} onRegisterGuard={registerAssessmentGuard} {...{account,instanceId,release,Btn,Field}} objects={perceptionObjects} releaseID={release?.id||null} currentAvailable={!!release&&!objectReadIssue} enabledBusinesses={instance?.enabled_business_ids||[]} onViewTask={(id,checkEntry)=>act(()=>choose(id,false,checkEntry))}/></RetainedWorkspaceSectionV142>
 <RetainedWorkspaceSectionV142 ref={observationOverviewTarget} key={'observation-day:'+dualIdentityKey+':'+(release?.id||'')} scopeKey={dualIdentityKey+':'+(release?.id||'')} summary="本实例当日资料：视频、音频与影像"><InstanceObservationDayV216 {...{account,instanceId,Btn}} instanceName={instance?.id===instanceId?instance.name:null} releaseId={instance?.id===instanceId&&release?.id&&instance.active_release_id===release.id?release.id:null} onViewTask={(id,checkEntry)=>act(()=>choose(id,false,checkEntry))}/></RetainedWorkspaceSectionV142>
 <RetainedWorkspaceSectionV142 key={'unit-quality:'+dualIdentityKey} scopeKey={dualIdentityKey} summary="传感数据质量与单位问题"><MqttUnitQualityWorkspace key={'unit-quality:'+account.workspace_id+':'+account.user_id} {...{account,Btn}}/></RetainedWorkspaceSectionV142>
 <RetainedWorkspaceSectionV142 ref={deviceOverviewTarget} key={'devices:'+dualIdentityKey} scopeKey={dualIdentityKey} summary="设备数据与每日整理"><p>这里保留原有详细记录与操作。历史关联不代表当前启用版本的当日覆盖范围；请先查看上方三类当日资料。</p><MqttDailyStudio key={"mqtt-daily:"+account.workspace_id+":"+account.username+":"+instanceId} {...{account,instanceId,Btn}}/><NativeReceiptStudio key={'native:'+account.workspace_id+':'+account.username+':'+instanceId} {...{account,instanceId,Btn}} onBusy={value=>{learnedDataProtected.current=value;}} currentAvailable={!!release&&!objectReadIssue} onOpenTask={(id,checkEntry)=>act(()=>choose(id,false,checkEntry))} onOpenSources={()=>{if(nativeSourcePanel.current){nativeSourcePanel.current.open=true;nativeSourcePanel.current.scrollIntoView?.({block:'start'});}}} objects={perceptionObjects} releaseID={release?.id||null}/><LocalObservationStudio key={account.workspace_id+':'+account.username+':'+instanceId} {...{account,instanceId,Btn,Field}} onRegisterGuard={registerLocalObservationGuard} objects={perceptionObjects} releaseID={release?.id||null}/><ImageryDailyStudio {...{account,instanceId,Btn}} onViewTask={id=>act(()=>choose(id))}/><AudioDailyStudio {...{account,instanceId,Btn}} onViewTask={id=>act(()=>choose(id))}/><Btn disabled={busy} onClick={()=>act(load)}>刷新业务收件</Btn><p>视频历史来源保存了 {observations.length} 条与本实例有关联声明的候选记录。当前版本归属以当日资料为准；拍摄时间待核。</p>{!daily.length?<p>还没有与本实例关联的视频设备整理记录。</p>:daily.map(d=><article className="media-form" key={d.id}><h3>{d.received_day} · {d.source_name}</h3><p>{d.status==='incomplete'?'有读取或处理记录待补齐':'已保存整理结果，仍有待核信息'} · {d.records.length} 次接收 · {d.records.reduce((n,r)=>n+r.saved_frames,0)} 张分析画面</p><p>以下保留原视频整理记录与接收操作，是否独立收到以原回执为准。日期不能当作拍摄日。</p><MediaDailyDelivery modality="video" dailyID={d.id} account={account} Btn={Btn}/>{d.records.map(r=><p key={r.id}>{r.mode==='automatic'?'自动接收':'人工启动接收'} · {r.processing_status==='succeeded'?'本地分析完成':r.processing_status==='failed'?'分析失败，原件保留':'处理状态待核'} · {r.business_task_ids.length} 项业务核查</p>)}</article>)}</RetainedWorkspaceSectionV142>
 </details>
 <details ref={manageArea} className="local-model-card handling-folder"><summary>管理工具与草稿恢复</summary>
 <section className="local-model-card"><Btn disabled={busy} onClick={()=>showObjectInputDrafts(false)}>查看本机对象草稿</Btn>{objectDrafts&&<><h2>本机保留的对象输入</h2><p>各窗口的原字段独立保留。恢复只回到填写或原编号核对，不会自动登记；旧版本字段不会自动替换当前定义。</p>{!objectDrafts.items.length&&<p>本页尚未读到对象草稿。</p>}{objectDrafts.items.map((row,index)=>{const definition=catalog.find(item=>item.key===row.form.type),issue=objectDraftIssue(row);return <article className="media-form" key={row.key}><h3>{definition?.name||'此前对象类型'} · 草稿 {index+1}</h3>{row.form.reference&&<p>原业务编号：{row.form.reference}</p>}<p>{row.kind==='legacy'?'旧本机保留稿；原保存时间未记录':row.at&&!Number.isNaN(Date.parse(row.at))?new Date(row.at).toLocaleString('zh-CN',{timeZone:'Asia/Shanghai'}):'原保存时间未记录'}</p>{Object.entries(row.form.attributes).map(([key,value],fieldIndex)=><p key={key}><strong>{definition?.fields.find(field=>field.key===key)?.label||'原字段 '+(fieldIndex+1)}：</strong><span style={{whiteSpace:'pre-wrap',overflowWrap:'anywhere'}}>{typeof value==='number'?numericDisplay(value):value===null?'明确为空':typeof value==='boolean'?value?'是':'否':value}</span></p>)}{row.form.objectAction&&<p>含原登记编号；恢复后先核对原结果，不会另建请求。</p>}{issue&&<p role="note">{issue}</p>}<Btn disabled={busy||!!objectAction||!!issue} onClick={()=>restoreObjectInputDraft(row)}>恢复这份对象草稿</Btn></article>;})}{objectDrafts.problem_count>0&&<p role="alert">另有本机记录无法核对；原内容保留，没有用空稿覆盖。</p>}{objectDrafts.next_offset!==null&&<Btn disabled={busy} onClick={()=>showObjectInputDrafts(true)}>显示更多对象草稿</Btn>}<Btn onClick={()=>setObjectDrafts(null)}>收起对象草稿</Btn></>}</section>
 </details>
 </main>;
}
