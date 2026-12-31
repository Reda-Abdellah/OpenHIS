// OpenELIS 3.2.1.4, with one change by OpenHIS, marked below (DEF-115).
//
// OpenELIS writes its patients, orders and results in its FHIR store after it has
// answered, and only once. When the store, or nginx on the way to it, was starting again
// at that moment, a validated result never reached OpenMRS, and nobody was told.
// Here, what the store has to receive waits in a table of the database, in order, until
// the store has it.
//
// To compile it again: see DateUtil.java.
package org.openelisglobal.dataexchange.fhir.service;

import ca.uhn.fhir.context.FhirContext;
import ca.uhn.fhir.rest.client.api.IGenericClient;
import ca.uhn.fhir.rest.server.exceptions.BaseServerResponseException;
import jakarta.annotation.PostConstruct;
import java.sql.Connection;
import java.sql.DriverManager;
import java.sql.PreparedStatement;
import java.sql.ResultSet;
import java.sql.SQLException;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.HashMap;
import java.util.List;
import java.util.Map;
import java.util.Optional;
import java.util.UUID;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.TimeoutException;
import java.util.concurrent.locks.ReentrantLock;
import java.util.function.Supplier;
import org.apache.commons.lang3.StringUtils;
import org.hl7.fhir.instance.model.api.IBaseBundle;
import org.hl7.fhir.r4.model.Bundle;
import org.hl7.fhir.r4.model.Bundle.BundleEntryComponent;
import org.hl7.fhir.r4.model.Bundle.BundleType;
import org.hl7.fhir.r4.model.DiagnosticReport;
import org.hl7.fhir.r4.model.Identifier;
import org.hl7.fhir.r4.model.Organization;
import org.hl7.fhir.r4.model.Patient;
import org.hl7.fhir.r4.model.Resource;
import org.hl7.fhir.r4.model.ResourceType;
import org.hl7.fhir.r4.model.ServiceRequest;
import org.hl7.fhir.r4.model.Specimen;
import org.hl7.fhir.r4.model.Task;
import org.openelisglobal.common.log.LogEvent;
import org.openelisglobal.dataexchange.fhir.FhirConfig;
import org.openelisglobal.dataexchange.fhir.FhirUtil;
import org.openelisglobal.dataexchange.fhir.exception.FhirLocalPersistingException;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.scheduling.annotation.Scheduled;
import org.springframework.stereotype.Service;

@Service
public class FhirPersistanceServiceImpl implements FhirPersistanceService {

    public static class FhirOperations {
        // theses are maps so you can see if the resources you're creating will collide,
        // the map key is not used otherwise
        Map<String, Resource> createResources; // will do a put with a new uuid
        Map<String, Resource> updateResources; // will do a put with the id used in the resource

        public FhirOperations() {
            createResources = new HashMap<>();
            updateResources = new HashMap<>();
        }

        public FhirOperations(int createSize, int updateSize) {
            createResources = new HashMap<>(createSize);
            updateResources = new HashMap<>(updateSize);
        }

        public void addAll(FhirOperations fhirOperationLists) {
            createResources.putAll(fhirOperationLists.createResources);
            updateResources.putAll(fhirOperationLists.updateResources);
        }
    }

    @Autowired
    private FhirConfig fhirConfig;
    @Autowired
    private FhirUtil fhirUtil;
    @Autowired
    private FhirContext fhirContext;

    IGenericClient localFhirClient;

    @PostConstruct
    public void init() {
        if (StringUtils.isNotBlank(fhirConfig.getLocalFhirStorePath())) {
            localFhirClient = fhirUtil.getFhirClient(fhirConfig.getLocalFhirStorePath());
        }
    }

    // ── OpenHIS, from here ──────────────────────────────────────────────────────
    private static final int TRIES = 3;
    private static final String LATER = "Kept in clinlims.fhir_waiting, for the FHIR store to receive later: ";
    private final ReentrantLock sending = new ReentrantLock(true);
    private volatile boolean tableReady;
    private volatile long down;

    /** Keep it, then send what waits, up to this one. If the store does not answer, the
     *  caller goes on: this is sent later. */
    private Bundle send(Bundle bundle) throws Exception {
        // The import of orders starts again every two minutes. What it copied would replace
        // what others have written since, such as an order that the clinician has stopped.
        if (StackWalker.getInstance().walk(calls -> calls
                .anyMatch(call -> call.getClassName().equals(FhirApiWorkFlowServiceImpl.class.getName())))) {
            return localFhirClient.transaction().withBundle(bundle).execute();
        }
        long id;
        try (Connection c = connect();
                PreparedStatement s = c.prepareStatement(
                        "INSERT INTO clinlims.fhir_waiting (bundle) VALUES (?) RETURNING id")) {
            s.setString(1, fhirContext.newJsonParser().encodeResourceToString(bundle));
            try (ResultSet r = s.executeQuery()) {
                r.next();
                id = r.getLong(1);
            }
        } catch (SQLException e) {
            LogEvent.logError(e);
            return localFhirClient.transaction().withBundle(bundle).execute(); // as before
        }
        try {
            return sendUpTo(id);
        } catch (TimeoutException e) {
            LogEvent.logWarn(this.getClass().getSimpleName(), "send", e.getMessage());
            return new Bundle();
        }
    }

    @Scheduled(initialDelay = 60 * 1000, fixedDelay = 30 * 1000)
    public void sendWaiting() {
        try {
            sendUpTo(Long.MAX_VALUE);
        } catch (Exception e) {
            LogEvent.logWarn(this.getClass().getSimpleName(), "sendWaiting", e.getMessage());
        }
    }

    /**
     * In order: an older version of a result must not replace a newer one. Returns the
     * answer to the last one. Throws TimeoutException if it is kept for later, and
     * another exception if the store refuses it.
     */
    private Bundle sendUpTo(long last) throws Exception {
        // The caller holds one of the 20 connections of OpenELIS: it must not wait for long.
        if (System.currentTimeMillis() - down < 5000 || !sending.tryLock(10, TimeUnit.SECONDS)) {
            throw new TimeoutException(LATER + "it is busy or does not answer");
        }
        try (Connection c = connect()) {
            Bundle answer = new Bundle();
            while (true) {
                long id;
                String bundle;
                try (PreparedStatement s = c.prepareStatement("SELECT id, bundle FROM clinlims.fhir_waiting"
                        + " WHERE refused IS NULL AND id <= ? ORDER BY id LIMIT 1")) {
                    s.setLong(1, last);
                    try (ResultSet r = s.executeQuery()) {
                        if (!r.next()) {
                            return answer;
                        }
                        id = r.getLong(1);
                        bundle = r.getString(2);
                    }
                }
                Exception refusal = null;
                for (int i = 0; i < TRIES; i++) {
                    try {
                        answer = fhirContext.newJsonParser().parseResource(Bundle.class,
                                localFhirClient.transaction().withBundle(bundle).execute());
                        refusal = null;
                        break;
                    } catch (Exception e) {
                        if (!storeAnswers()) {
                            down = System.currentTimeMillis();
                            throw new TimeoutException(LATER + e.getMessage());
                        }
                        refusal = e;
                        Thread.sleep(500);
                    }
                }
                // What the store refuses stays in the table, with the reason, and does not
                // hold up the rest.
                try (PreparedStatement s = c.prepareStatement(
                        refusal == null ? "DELETE FROM clinlims.fhir_waiting WHERE id = ?"
                                : "UPDATE clinlims.fhir_waiting SET refused = ? WHERE id = ?")) {
                    if (refusal != null) {
                        s.setString(1, String.valueOf(refusal.getMessage()));
                        LogEvent.logError(refusal);
                    }
                    s.setLong(refusal == null ? 1 : 2, id);
                    s.executeUpdate();
                }
                if (refusal != null && id == last) {
                    throw refusal;
                }
            }
        } finally {
            sending.unlock();
        }
    }

    /**
     * The order that a result answers, for a result that must be kept while the store is
     * down. It then has no link to this order, which OpenMRS does not need.
     */
    private <T> Optional<T> ifStoreAnswers(Supplier<Optional<T>> search) {
        if (System.currentTimeMillis() - down < 5000) {
            return Optional.empty();
        }
        try {
            return search.get();
        } catch (BaseServerResponseException e) {
            down = System.currentTimeMillis();
            LogEvent.logWarn(this.getClass().getSimpleName(), "ifStoreAnswers", e.getMessage());
            return Optional.empty();
        }
    }

    /** A search: the store also refuses everything when its database is down. */
    private boolean storeAnswers() {
        try {
            localFhirClient.search().forResource(Organization.class).count(1).returnBundle(Bundle.class).execute();
            return true;
        } catch (Exception e) {
            return false;
        }
    }

    /**
     * Not one of the connections of OpenELIS: its callers hold one each while they are
     * here, so they could wait for each other for ever.
     */
    private Connection connect() throws SQLException {
        Connection c = DriverManager.getConnection(System.getProperty("datasource.url"),
                System.getProperty("datasource.username"), System.getProperty("datasource.password"));
        if (!tableReady) {
            try (PreparedStatement s = c.prepareStatement("CREATE TABLE IF NOT EXISTS clinlims.fhir_waiting"
                    + " (id bigserial PRIMARY KEY, bundle text NOT NULL, since timestamptz DEFAULT now(),"
                    + " refused text)")) {
                s.execute();
                tableReady = true;
            } catch (SQLException e) {
                c.close();
                throw e;
            }
        }
        return c;
    }
    // ── to here ─────────────────────────────────────────────────────────────────

    @Override
    public Bundle createFhirResourceInFhirStore(Resource resource) throws FhirLocalPersistingException {
        String id = resource.getIdElement().getIdPart() == null ? "" : resource.getIdElement().getIdPart();
        return createFhirResourcesInFhirStore(Map.of(id, resource));
    }

    @Override
    public Bundle updateFhirResourceInFhirStore(Resource resource) throws FhirLocalPersistingException {
        return updateFhirResourcesInFhirStore(Map.of(resource.getIdElement().getIdPart(), resource));
    }

    @Override
    public Bundle createFhirResourcesInFhirStore(Map<String, Resource> resources) throws FhirLocalPersistingException {
        Bundle transactionBundle = makeTransactionBundleForCreate(resources);
        Bundle transactionResponseBundle = new Bundle();
        try {
            transactionResponseBundle = send(transactionBundle);
        } catch (Exception e) {
            LogEvent.logError(e);
            throw new FhirLocalPersistingException(e);
        }
        return transactionResponseBundle;
    }

    @Override
    public Bundle updateFhirResourcesInFhirStore(Map<String, Resource> resources) throws FhirLocalPersistingException {
        Bundle transactionBundle = makeTransactionBundleForUpdate(resources);
        Bundle transactionResponseBundle = new Bundle();
        try {
            transactionResponseBundle = send(transactionBundle);
        } catch (Exception e) {
            LogEvent.logError(e);
            throw new FhirLocalPersistingException(e);
        }
        return transactionResponseBundle;
    }

    @Override
    public Bundle createUpdateFhirResourcesInFhirStore(Map<String, Resource> createResources,
            Map<String, Resource> updateResources) throws FhirLocalPersistingException {
        Bundle transactionBundle = new Bundle();
        transactionBundle.setType(BundleType.TRANSACTION);
        addUpdatesToTransactionBundle(updateResources, transactionBundle);
        addCreateToTransactionBundle(createResources, transactionBundle);
        Bundle transactionResponseBundle = new Bundle();
        try {
            LogEvent.logTrace(this.getClass().getSimpleName(), "",
                    "creating resources: " + fhirContext.newJsonParser().encodeResourceToString(transactionBundle));
            transactionResponseBundle = send(transactionBundle);
            LogEvent.logTrace(this.getClass().getSimpleName(), "", "created resources: "
                    + fhirContext.newJsonParser().encodeResourceToString(transactionResponseBundle));
        } catch (Exception e) {
            LogEvent.logError(e);
            throw new FhirLocalPersistingException(e);
        }
        return transactionResponseBundle;
    }

    @Override
    public Bundle createUpdateFhirResourcesInFhirStore(FhirOperations fhirOperations)
            throws FhirLocalPersistingException {
        List<FhirOperations> fhirOperationsList = Arrays.asList(fhirOperations);
        return createUpdateFhirResourcesInFhirStore(fhirOperationsList);
    }

    @Override
    public Bundle createUpdateFhirResourcesInFhirStore(List<FhirOperations> fhirOperationsList)
            throws FhirLocalPersistingException {
        Bundle transactionBundle = new Bundle();
        transactionBundle.setType(BundleType.TRANSACTION);
        for (FhirOperations fhirOperations : fhirOperationsList) {
            addCreateToTransactionBundle(fhirOperations.createResources, transactionBundle);
            addUpdatesToTransactionBundle(fhirOperations.updateResources, transactionBundle);
        }
        Bundle transactionResponseBundle = new Bundle();
        try {
            LogEvent.logTrace(this.getClass().getSimpleName(), "",
                    "creating resources: " + fhirContext.newJsonParser().encodeResourceToString(transactionBundle));
            transactionResponseBundle = send(transactionBundle);
            LogEvent.logTrace(this.getClass().getSimpleName(), "", "created resources: "
                    + fhirContext.newJsonParser().encodeResourceToString(transactionResponseBundle));
        } catch (Exception e) {
            LogEvent.logError(e);
            throw new FhirLocalPersistingException(e);
        }
        return transactionResponseBundle;
    }

    @Override
    public List<ServiceRequest> getAllServiceRequestByAccessionNumber(String accessionNumber) {
        List<ServiceRequest> serviceRequests = new ArrayList<>();
        Bundle searchBundle = localFhirClient.search().forResource(ServiceRequest.class) //
                .returnBundle(Bundle.class) //
                .where(ServiceRequest.IDENTIFIER.exactly()
                        .systemAndIdentifier(fhirConfig.getOeFhirSystem() + "/samp_labNo", accessionNumber)) //
                .execute();
        for (BundleEntryComponent entry : searchBundle.getEntry()) {
            serviceRequests.add((ServiceRequest) entry.getResource());
        }
        while (searchBundle.getLink(IBaseBundle.LINK_NEXT) != null) {
            searchBundle = localFhirClient.loadPage().next(searchBundle).execute();
            for (BundleEntryComponent entry : searchBundle.getEntry()) {
                serviceRequests.add((ServiceRequest) entry.getResource());
            }
        }
        return serviceRequests;
    }

    @Override
    public Optional<Organization> getFhirOrganizationByName(String orgName) {
        Bundle bundle = localFhirClient.search() //
                .forResource(Organization.class) //
                .returnBundle(Bundle.class) //
                .where(Organization.NAME.matchesExactly().value(orgName)) //
                .execute();
        if (bundle.hasEntry()) {
            return Optional.of((Organization) bundle.getEntryFirstRep().getResource());
        }
        return Optional.empty();
    }

    @Override
    public Optional<Patient> getPatientByUuid(String uuid) {

        try {

            if (localFhirClient == null) {
                LogEvent.logError(this.getClass().getSimpleName(), "getPatientByUuid",
                        "Local FHIR client is null — store unavailable");
                return Optional.empty();
            }

            Bundle bundle = localFhirClient.search().forResource(Patient.class).returnBundle(Bundle.class).where(
                    Patient.IDENTIFIER.exactly().systemAndIdentifier(fhirConfig.getOeFhirSystem() + "/pat_uuid", uuid))
                    .execute();

            if (bundle != null && bundle.hasEntry()) {
                return Optional.of((Patient) bundle.getEntryFirstRep().getResource());
            }

            return Optional.empty();

        } catch (Exception e) {

            LogEvent.logError(this.getClass().getSimpleName(), "getPatientByUuid",
                    "Local FHIR store unavailable for uuid=" + uuid + " : " + e.getMessage());

            return Optional.empty();
        }
    }

    @Override
    public Optional<ServiceRequest> getServiceRequestByAnalysisUuid(String uuid) {
        Bundle bundle = localFhirClient.search() //
                .forResource(ServiceRequest.class) //
                .returnBundle(Bundle.class) //
                .where(ServiceRequest.IDENTIFIER.exactly()
                        .systemAndIdentifier(fhirConfig.getOeFhirSystem() + "/analysis_uuid", uuid)) //
                .execute();
        if (bundle.hasEntry()) {
            return Optional.of((ServiceRequest) bundle.getEntryFirstRep().getResource());
        }
        return Optional.empty();
    }

    @Override
    public Optional<Specimen> getSpecimenBySampleItemUuid(String uuid) {
        Bundle bundle = localFhirClient.search() //
                .forResource(Specimen.class) //
                .returnBundle(Bundle.class) //
                .where(Specimen.IDENTIFIER.exactly()
                        .systemAndIdentifier(fhirConfig.getOeFhirSystem() + "/sampleItem_uuid", uuid)) //
                .execute();
        if (bundle.hasEntry()) {
            return Optional.of((Specimen) bundle.getEntryFirstRep().getResource());
        }
        return Optional.empty();
    }

    @Override
    public Optional<DiagnosticReport> getDiagnosticReportByAnalysisUuid(String uuid) {
        Bundle bundle = localFhirClient.search() //
                .forResource(DiagnosticReport.class) //
                .returnBundle(Bundle.class) //
                .where(DiagnosticReport.IDENTIFIER.exactly()
                        .systemAndIdentifier(fhirConfig.getOeFhirSystem() + "/analysisResult_uuid", uuid)) //
                .execute();
        if (bundle.hasEntry()) {
            return Optional.of((DiagnosticReport) bundle.getEntryFirstRep().getResource());
        }
        return Optional.empty();
    }

    @Override
    public Bundle makeTransactionBundleForCreate(Map<String, Resource> resources) {
        Bundle transactionBundle = new Bundle();
        transactionBundle.setType(BundleType.TRANSACTION);
        addCreateToTransactionBundle(resources, transactionBundle);
        return transactionBundle;
    }

    public Bundle makeTransactionBundleForUpdate(Map<String, Resource> resources) {
        Bundle transactionBundle = new Bundle();
        transactionBundle.setType(BundleType.TRANSACTION);
        addUpdatesToTransactionBundle(resources, transactionBundle);
        return transactionBundle;
    }

    public Bundle addCreateToTransactionBundle(Map<String, Resource> createResources, Bundle transactionBundle) {
        for (Resource resource : createResources.values()) {
            String id = UUID.randomUUID().toString();
            String resourceType = resource.getResourceType().toString();
            if (ResourceType.Patient.toString().equalsIgnoreCase(resourceType)) {
                Patient patient = (Patient) resource;
                if (!patient.getIdentifier().stream()
                        .anyMatch(e -> e.getSystem().equals(fhirConfig.getOeFhirSystem() + "/pat_uuid"))) {
                    patient.addIdentifier(
                            new Identifier().setValue(id).setSystem(fhirConfig.getOeFhirSystem() + "/pat_uuid"));
                }
            }
            transactionBundle.addEntry().setFullUrl(resource.getIdElement().getValue()).setResource(resource)
                    .getRequest().setUrl(resourceType + "/" + id).setMethod(Bundle.HTTPVerb.PUT);
        }
        return transactionBundle;
    }

    public Bundle addUpdatesToTransactionBundle(Map<String, Resource> updateResources, Bundle transactionBundle) {
        for (Resource resource : updateResources.values()) {
            transactionBundle.addEntry().setFullUrl(resource.getIdElement().getValue()).setResource(resource)
                    .getRequest().setUrl(resource.getResourceType() + "/" + resource.getIdElement().getIdPart())
                    .setMethod(Bundle.HTTPVerb.PUT);
        }
        return transactionBundle;
    }

    @Override
    public Optional<Task> getTaskBasedOnServiceRequest(String referringId) {
        return ifStoreAnswers(() -> findTaskBasedOnServiceRequest(referringId)); // OpenHIS
    }

    private Optional<Task> findTaskBasedOnServiceRequest(String referringId) {

        Bundle bundle = localFhirClient.search() //
                .forResource(Task.class) //
                .returnBundle(Bundle.class) //
                .where(Task.BASED_ON.hasId(referringId)) //
                .execute();
        if (bundle.hasEntry()) {
            return Optional.of((Task) bundle.getEntryFirstRep().getResource());
        }
        LogEvent.logDebug(FhirPersistanceServiceImpl.class.getName(), "getTaskBasedOnServiceRequest",
                "no task found based-on serviceRequest " + referringId);
        LogEvent.logDebug(FhirPersistanceServiceImpl.class.getName(), "getTaskBasedOnServiceRequest",
                "trying to find service requests that have an identifier equal to " + referringId);

        ServiceRequest serviceRequest = null;

        bundle = localFhirClient.search() //
                .forResource(ServiceRequest.class) //
                .returnBundle(Bundle.class) //
                .where(ServiceRequest.IDENTIFIER.exactly().identifier(referringId)) //
                .execute();
        if (bundle.hasEntry()) {
            serviceRequest = (ServiceRequest) bundle.getEntryFirstRep().getResource();
        }
        if (serviceRequest == null) {
            LogEvent.logDebug(this.getClass().getSimpleName(), "", "no service request with identifier " + referringId);
            for (String remotePath : fhirConfig.getRemoteStorePaths()) {

                bundle = localFhirClient.search() //
                        .forResource(ServiceRequest.class) //
                        .returnBundle(Bundle.class) //
                        .where(ServiceRequest.IDENTIFIER.exactly().systemAndIdentifier(remotePath, referringId)) //
                        .execute();
                if (bundle.hasEntry()) {
                    serviceRequest = (ServiceRequest) bundle.getEntryFirstRep().getResource();
                }
            }
        }
        if (serviceRequest == null) {
            LogEvent.logDebug(this.getClass().getSimpleName(), "",
                    "no service request with identifier " + referringId + " with configured systems");
        } else {
            LogEvent.logDebug(FhirPersistanceServiceImpl.class.getName(), "getTaskBasedOnServiceRequest",
                    "found serviceRequest " + serviceRequest.getIdElement().getIdPart()
                            + " with an equal identifier to " + referringId);
            bundle = localFhirClient.search() //
                    .forResource(Task.class) //
                    .returnBundle(Bundle.class) //
                    .where(Task.BASED_ON.hasId(serviceRequest.getIdElement().getIdPart())) //
                    .execute();
            if (bundle.hasEntry()) {
                return Optional.of((Task) bundle.getEntryFirstRep().getResource());
            }
            LogEvent.logDebug(FhirPersistanceServiceImpl.class.getName(), "getTaskBasedOnServiceRequest",
                    "no task found based-on serviceRequest " + serviceRequest.getIdElement().getIdPart());
        }

        return Optional.empty();
    }

    @Override
    public Optional<ServiceRequest> getServiceRequestByReferingId(String referringId) {
        return ifStoreAnswers(() -> findServiceRequestByReferingId(referringId)); // OpenHIS
    }

    private Optional<ServiceRequest> findServiceRequestByReferingId(String referringId) {
        ServiceRequest serviceRequest = null;
        Bundle bundle = localFhirClient.search() //
                .forResource(ServiceRequest.class) //
                .returnBundle(Bundle.class) //
                .where(ServiceRequest.IDENTIFIER.exactly().identifier(referringId)) //
                .execute();
        if (bundle.hasEntry()) {
            serviceRequest = (ServiceRequest) bundle.getEntryFirstRep().getResource();
        }
        if (serviceRequest == null) {
            LogEvent.logDebug(this.getClass().getName(), "", "no service request with identifier " + referringId);
            for (String remotePath : fhirConfig.getRemoteStorePaths()) {

                bundle = localFhirClient.search() //
                        .forResource(ServiceRequest.class) //
                        .returnBundle(Bundle.class) //
                        .where(ServiceRequest.IDENTIFIER.exactly().systemAndIdentifier(remotePath, referringId)) //
                        .execute();
                if (bundle.hasEntry()) {
                    serviceRequest = (ServiceRequest) bundle.getEntryFirstRep().getResource();
                }
            }
        }
        if (serviceRequest == null) {
            LogEvent.logDebug(this.getClass().getName(), "", "no service request with identifier " + referringId);

            bundle = localFhirClient.search() //
                    .forResource(ServiceRequest.class) //
                    .returnBundle(Bundle.class) //
                    .where(ServiceRequest.RES_ID.exactly().code(referringId)).execute();
            if (bundle.hasEntry()) {
                serviceRequest = (ServiceRequest) bundle.getEntryFirstRep().getResource();
            }
        }
        if (serviceRequest == null) {
            LogEvent.logDebug(this.getClass().getName(), "",
                    "no service request with identifier " + referringId + " with configured systems");
        } else {
            return Optional.of(serviceRequest);
        }
        return Optional.empty();
    }

    @Override
    public Optional<Task> getTaskBasedOnTask(String taskId) {
        Bundle bundle = localFhirClient.search() //
                .forResource(Task.class) //
                .returnBundle(Bundle.class) //
                .where(Task.BASED_ON.hasId(taskId)) //
                .execute();
        if (bundle.hasEntry()) {
            return Optional.of((Task) bundle.getEntryFirstRep().getResource());
        }

        LogEvent.logDebug(FhirPersistanceServiceImpl.class.getName(), "getTaskBasedOnTask",
                "no task found based-on task " + taskId);
        LogEvent.logDebug(FhirPersistanceServiceImpl.class.getName(), "getTaskBasedOnTask",
                "trying to find task that have an identifier equal to " + taskId);

        Task task = null;

        bundle = localFhirClient.search() //
                .forResource(Task.class) //
                .returnBundle(Bundle.class) //
                .where(Task.IDENTIFIER.exactly().identifier(taskId)) //
                .execute();
        if (bundle.hasEntry()) {
            task = (Task) bundle.getEntryFirstRep().getResource();
        }
        if (task == null) {
            LogEvent.logDebug(this.getClass().getSimpleName(), "", "no task with identifier " + taskId);
            for (String remotePath : fhirConfig.getRemoteStorePaths()) {

                bundle = localFhirClient.search() //
                        .forResource(Task.class) //
                        .returnBundle(Bundle.class) //
                        .where(Task.IDENTIFIER.exactly().systemAndIdentifier(remotePath, taskId)) //
                        .execute();
                if (bundle.hasEntry()) {
                    task = (Task) bundle.getEntryFirstRep().getResource();
                }
            }
        }
        if (task == null) {
            LogEvent.logDebug(this.getClass().getSimpleName(), "",
                    "no task with identifier " + taskId + " with configured systems");
        } else {
            LogEvent.logDebug(FhirPersistanceServiceImpl.class.getName(), "getTaskBasedOnTask",
                    "found task " + task.getIdElement().getIdPart() + " with an equal identifier to " + taskId);
            bundle = localFhirClient.search() //
                    .forResource(Task.class) //
                    .returnBundle(Bundle.class) //
                    .where(Task.BASED_ON.hasId(task.getIdElement().getIdPart())) //
                    .execute();
            if (bundle.hasEntry()) {
                return Optional.of((Task) bundle.getEntryFirstRep().getResource());
            }
            LogEvent.logWarn(FhirPersistanceServiceImpl.class.getName(), "getTaskBasedOnTask",
                    "no task found based-on task" + task.getIdElement().getIdPart());
        }

        return Optional.empty();
    }
}
