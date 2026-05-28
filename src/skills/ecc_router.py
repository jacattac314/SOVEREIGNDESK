from pydantic import BaseModel, Field
from typing import Dict, Any, List, Optional

class NotionPRDGenerate(BaseModel):
    """Schema for automated Product Requirements Document generation."""
    database_id: str = Field(..., description="Target Notion Database UUID.")
    title: str = Field(..., description="Document title.")
    metadata: Dict[str, Any] = Field(default_factory=dict, description="RBAC, Audit, and Epic labels.")

class SlackWebhookTrigger(BaseModel):
    """Schema for cross-channel agent notifications."""
    channel_id: str = Field(..., description="Destination Slack channel.")
    blocks: List[Dict[str, Any]] = Field(..., description="Block Kit UI JSON payload.")

class JiraTicketCreate(BaseModel):
    """Schema for automated Jira ticket creation."""
    project_key: str = Field(..., description="Jira Project Key.")
    summary: str = Field(..., description="Brief summary/title of the issue.")
    description: str = Field(..., description="Detailed description of the issue.")
    priority: str = Field("Medium", description="Issue priority level.")

class GmailNotificationSend(BaseModel):
    """Schema for automated Gmail alerts and reports."""
    recipient: str = Field(..., description="Recipient email address.")
    subject: str = Field(..., description="Subject of the email.")
    body: str = Field(..., description="HTML or plain text body of the email.")
